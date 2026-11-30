"""EDF+ annotation editing: list, add, edit and delete annotations.

Storage (EDF+ spec 2.2): annotations are 'TALs' inside the 'EDF Annotations'
channel of each data record. Each record's first TAL is its time-keeping
stamp. A TAL may be stored in any data record (except record-specific ones)
but may not overflow into the next record, and the order of TALs is free.

Saving strategy:
* In place (normal case): deleted texts are taken out of their TAL, new and
  edited annotations are placed into free space, starting with the record
  whose time covers the onset, then the nearest records. Only changed
  annotation blocks are written; signal data is never touched.
* Rewrite (only when needed): if no record has room, or the file has no
  annotation channel (plain EDF), a new file is written next to the original
  with a larger (or new) annotation channel, verified (annotations re-read,
  signal data checksummed), and only then replaces the original.

Unchanged annotations keep their exact original bytes.
"""

from __future__ import annotations

import os
import zlib
from bisect import bisect_right
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

from . import core
from .core import (EDFFormatError, EDFHeader, FIXED_HEADER, MONTHS, PATIENT, RECORDING,
                   RESERVED, HEADER_BYTES, N_RECORDS, N_SIGNALS, _fit, read_header)

SIG_FIELDS = (16, 80, 8, 8, 8, 8, 8, 80, 8, 32)   # per-channel header field widths
SPR_FIELD = 8                                       # index of 'samples per record'
NEW_CHANNEL = ("EDF Annotations", "", "", "-1", "1", "-32768", "32767", "", "0", "")
HEADROOM = 120          # spare bytes per record after a rewrite, for later additions
DEFAULT_BLOCK = 120     # bytes per record for a newly created annotation channel


class AnnotationError(ValueError):
    pass


# --- number formats (EDF+ 2.2.2) --------------------------------------------

def fmt_seconds(d: Decimal, signed: bool) -> bytes:
    """'+12.5' / '12.5' : no exponent, fraction only when needed."""
    neg = d < 0
    text = f"{abs(d):f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    text = text or "0"
    if signed:
        text = ("-" if neg else "+") + text
    elif neg:
        raise AnnotationError("duration cannot be negative")
    return text.encode("ascii")


def _num(raw: bytes) -> Decimal:
    try:
        return Decimal(raw.decode("ascii"))
    except (InvalidOperation, UnicodeDecodeError):
        raise EDFFormatError(f"bad time stamp {raw!r} in annotations") from None


def clean_text(text: str) -> str:
    """EDF+ annotation text: UTF-8, no control characters except TAB/LF/CR."""
    out = "".join(c for c in text if ord(c) >= 32 or c in "\t\n\r")
    return out.strip()


# --- data model ---------------------------------------------------------------

@dataclass
class TAL:
    onset: bytes
    duration: bytes | None
    texts: list[bytes]
    timekeeping: bool = False

    def to_bytes(self) -> bytes:
        stamp = self.onset + (b"\x15" + self.duration if self.duration is not None else b"")
        return stamp + b"\x14" + b"".join(t + b"\x14" for t in self.texts) + b"\x00"


@dataclass
class Block:
    record: int
    channel: int          # 0 = first annotation channel of the record
    offset: int           # file offset
    size: int             # bytes available on disk (shorter in a truncated last record)
    raw: bytes
    tals: list[TAL]
    unreadable: bool = False   # had data that couldn't be read (removed on saving)

    def to_bytes(self) -> bytes:
        data = b"".join(t.to_bytes() for t in self.tals)
        if len(data) > self.size:
            raise AnnotationError("annotation block overflow")
        return data.ljust(self.size, b"\x00")

    def used(self) -> int:
        return sum(len(t.to_bytes()) for t in self.tals)


@dataclass
class Annotation:
    onset: Decimal                 # seconds from the start of the file
    duration: Decimal | None
    text: str
    key: tuple[int, int, int] | None = None    # (block, tal, text) for stored ones
    # for an edited annotation: its original (onset, duration). If the times were
    # not changed, they are not re-checked (recording systems sometimes store
    # annotations just past the end of the file, and those must stay editable)
    orig_times: tuple | None = field(default=None, compare=False)

    def tal(self) -> TAL:
        return TAL(fmt_seconds(self.onset, True),
                   None if self.duration is None else fmt_seconds(self.duration, False),
                   [self.text.encode("utf-8")])

    def signature(self) -> tuple:
        dur = None if self.duration is None else self.duration.normalize()
        return (self.onset.normalize(), dur, self.text)


def _valid_number(raw: bytes, signed: bool) -> bool:
    if not raw or any(c not in b"+-.0123456789" for c in raw):
        return False
    try:
        Decimal(raw.decode("ascii"))
    except InvalidOperation:
        return False
    return (raw[:1] in (b"+", b"-")) if signed else (raw[:1] not in (b"+", b"-"))


def parse_block(raw: bytes) -> tuple[list[TAL], bool]:
    """Readable entries, and whether unreadable data followed them.

    Everything from the first unreadable entry to the end of the block counts as
    unreadable: it can't be shown or checked, so it is removed on saving."""
    tals = []
    pos = 0
    while pos < len(raw) and raw[pos] != 0:
        end = raw.find(b"\x00", pos)
        if end < 0:
            return tals, True
        parts = raw[pos:end].split(b"\x14")
        stamp = parts[0].split(b"\x15")
        dur = stamp[1] if len(stamp) > 1 and stamp[1] else None
        if (len(parts) < 2 or len(stamp) > 2 or not _valid_number(stamp[0], True)
                or (dur is not None and not _valid_number(dur, False))):
            return tals, True
        pos = end + 1
        texts = parts[1:-1] if parts[-1] == b"" else parts[1:]
        tals.append(TAL(stamp[0], dur, texts))
    # anything other than padding after the last entry is unreadable too
    return tals, any(raw[pos:])


# --- document -----------------------------------------------------------------

@dataclass
class AnnotationDoc:
    path: Path
    header: EDFHeader
    blocks: list[Block] = field(default_factory=list)
    record_starts: list[Decimal] = field(default_factory=list)
    annotations: list[Annotation] = field(default_factory=list)
    record_duration: Decimal = Decimal(0)
    in_place_ok: bool = True        # False: saving needs a rewrite (no channel / no stamps)
    note: str = ""                  # why a rewrite is needed, for the UI
    unreadable_records: int = 0     # records whose annotation data couldn't be read

    # ---- loading
    @classmethod
    def load(cls, path: str | os.PathLike) -> "AnnotationDoc":
        h = read_header(path)
        doc = cls(Path(path), h)
        try:
            doc.record_duration = Decimal(h.raw[core.RECORD_DURATION].decode("ascii").strip())
        except InvalidOperation:
            raise EDFFormatError("record duration is not a number") from None
        if not h.annotation_signals:
            doc.in_place_ok = False
            doc.note = "This file has no annotation channel."
            doc.record_starts = [doc.record_duration * r for r in range(h.complete_records)]
            return doc
        blocks: list[Block] = []
        group: list = []
        for span in core._annotation_spans(h):
            blocks.append(None)        # placeholder, filled below
            group.append((len(blocks) - 1, span))
        with open(h.path, "rb") as f:
            # read in large chunks, like the cleaner (few requests on network drives)
            i = 0
            while i < len(group):
                start = group[i][1][0]
                j = i
                while j < len(group) and group[j][1][0] + group[j][1][1] - start <= core.CHUNK_BYTES:
                    j += 1
                j = max(j, i + 1)
                f.seek(start)
                buf = f.read(group[j - 1][1][0] + group[j - 1][1][1] - start)
                for idx, (off, length, first, cut) in group[i:j]:
                    raw = buf[off - start: off - start + length]
                    rec = (off - h.header_bytes) // h.record_size
                    ch = 0 if first else 1
                    blocks[idx] = Block(rec, ch, off, length, raw, [])
                i = j
        doc.blocks = blocks
        doc._parse_blocks()
        return doc

    def _parse_blocks(self) -> None:
        """Build time stamps and the annotation list from the blocks' raw bytes
        (in memory: used after loading and after an in-place save)."""
        doc, h, blocks = self, self.header, self.blocks
        doc.annotations = []
        starts: dict[int, Decimal] = {}
        missing: list[Block] = []
        for b in blocks:
            b.tals, b.unreadable = parse_block(b.raw)
            if b.channel == 0:
                if b.tals and b.tals[0].texts[:1] == [b""]:
                    b.tals[0].timekeeping = True
                    starts[b.record] = _num(b.tals[0].onset)
                else:
                    missing.append(b)
        n_rec = max((b.record for b in blocks), default=-1) + 1
        if missing and not h.is_edfplus:
            # annotation channel without the EDF+ marker and without time stamps:
            # saving converts it to proper EDF+ by rewriting the file
            doc.in_place_ok = False
            doc.note = "The annotation channel has no time stamps."
        elif missing and h.raw[RESERVED].startswith(b"EDF+D"):
            # interrupted recording: record times can't be reconstructed safely
            raise EDFFormatError("this interrupted (EDF+D) recording has damaged time "
                                 "stamps, so its annotations can't be edited safely")
        elif missing:
            # continuous EDF+C: record r starts at r x record duration, so a damaged
            # time stamp can be rebuilt exactly
            for b in missing:
                stamp = fmt_seconds(doc.record_duration * b.record, True)
                # readable entries after a damaged stamp can't be trusted either
                b.tals = [TAL(stamp, None, [b""], True)]
                b.unreadable = True
                starts[b.record] = doc.record_duration * b.record
        doc.unreadable_records = len({b.record for b in blocks if b.unreadable})
        if len(starts) == n_rec:
            doc.record_starts = [starts[r] for r in range(n_rec)]
        else:
            doc.record_starts = [doc.record_duration * r for r in range(n_rec)]
        for bi, b in enumerate(blocks):
            for ti, t in enumerate(b.tals):
                onset = _num(t.onset)
                dur = None if t.duration is None else _num(t.duration)
                for xi, txt in enumerate(t.texts):
                    if t.timekeeping and xi == 0:
                        continue                       # the empty time-keeping entry
                    doc.annotations.append(Annotation(
                        onset, dur, txt.decode("utf-8", "replace"), (bi, ti, xi)))

    # ---- info for the UI
    @property
    def start(self) -> datetime | None:
        return self.header.start

    @property
    def length(self) -> Decimal:
        if not self.record_starts:
            return Decimal(0)
        return self.record_starts[-1] + self.record_duration

    def clock(self, onset: Decimal) -> datetime | None:
        return None if self.start is None else self.start + timedelta(seconds=float(onset))

    def validate(self, a: Annotation) -> None:
        """Checks for a new or edited annotation (stored ones are not re-checked)."""
        if a.key is not None:
            return
        if not a.text:
            raise AnnotationError("Enter the annotation text.")
        if a.orig_times is not None and a.orig_times == (a.onset, a.duration):
            return                         # times unchanged: keep them as they were
        if a.onset < 0 or a.onset > self.length:
            raise AnnotationError("The onset is outside the recording.")
        if a.duration is not None and a.duration < 0:
            raise AnnotationError("The offset is before the onset.")
        if a.duration is not None and a.onset + a.duration > self.length:
            raise AnnotationError("The offset is after the end of the recording.")

    # ---- saving
    def plan(self, working: list[Annotation]) -> tuple[str, list[Block] | None]:
        """('in-place', changed blocks) or ('rewrite', None)."""
        if not self.in_place_ok:
            return "rewrite", None
        keep = {a.key for a in working if a.key is not None}
        new = sorted((a for a in working if a.key is None), key=lambda a: a.onset)
        blocks = [Block(b.record, b.channel, b.offset, b.size, b.raw,
                        [TAL(t.onset, t.duration, list(t.texts), t.timekeeping) for t in b.tals],
                        b.unreadable)
                  for b in self.blocks]
        # 1. drop deleted (or edited) texts
        for bi, b in enumerate(blocks):
            out = []
            for ti, t in enumerate(b.tals):
                texts = [x for xi, x in enumerate(t.texts)
                         if (t.timekeeping and xi == 0) or (bi, ti, xi) in keep]
                if texts or t.timekeeping:
                    t.texts = texts
                    out.append(t)
            b.tals = out
        # 2. place new annotations: covering record first, then nearest records
        by_record: dict[int, list[int]] = {}
        for bi, b in enumerate(blocks):
            by_record.setdefault(b.record, []).append(bi)
        free = {bi: b.size - b.used() for bi, b in enumerate(blocks)}
        n_rec = len(self.record_starts)
        for a in new:
            tal = a.tal()
            need = len(tal.to_bytes())
            home = max(0, bisect_right(self.record_starts, a.onset) - 1)
            placed = False
            for step in range(n_rec):
                for rec in ((home + step, home - step) if step else (home,)):
                    if not 0 <= rec < n_rec:
                        continue
                    for bi in by_record.get(rec, []):
                        if free[bi] >= need:
                            blocks[bi].tals.append(tal)
                            free[bi] -= need
                            placed = True
                            break
                    if placed:
                        break
                if placed:
                    break
            if not placed:
                return "rewrite", None
        changed = [b for b in blocks if b.to_bytes() != b.raw]
        return "in-place", changed

    def save(self, working: list[Annotation], progress=None) -> str:
        """Write the working list to the file. Returns 'in-place' or 'rewrite'."""
        for a in working:
            self.validate(a)            # only new or edited ones are checked
        mode, changed = self.plan(working)
        expected = Counter(a.signature() for a in working)
        if mode == "in-place":
            writes = [(b.offset, b.to_bytes()) for b in changed]
            if writes:
                with open(self.path, "r+b") as f:
                    for off, data in writes:
                        f.seek(off)
                        f.write(data)
                    f.flush()
                    os.fsync(f.fileno())
                # verify: read back exactly what was written (not the whole file)
                with open(self.path, "rb") as f:
                    for off, data in writes:
                        f.seek(off)
                        if f.read(len(data)) != data:
                            raise AnnotationError("verification failed after saving: the "
                                                  "bytes read back differ from what was written")
            # update the document in memory instead of re-reading the file
            index = {b.offset: i for i, b in enumerate(self.blocks)}
            for off, data in writes:
                self.blocks[index[off]].raw = data
            self._parse_blocks()
            if Counter(a.signature() for a in self.annotations) != expected \
                    or self.unreadable_records:
                raise AnnotationError("verification failed after saving: the annotations "
                                      "read back differ from what was saved")
            return mode
        self._rewrite(working, expected, progress)
        return mode

    # ---- packing for a rewrite
    @staticmethod
    def _pack(stamps: list[bytes], starts: list[Decimal], working: list[Annotation],
              old_block: int) -> tuple[list[list[TAL]], int]:
        """Choose the annotation block size and place every annotation.

        Each annotation goes into the record whose time covers its onset, or, if
        that record is full, the next records with room (EDF+ allows any record).
        The block size only needs to fit the longest single entry plus an even
        share of the total, so a burst of detections in one second no longer
        makes every record of the file bigger."""
        n_rec = len(stamps)
        tals = [(a.onset, a.tal()) for a in sorted(working, key=lambda a: a.onset)]
        sizes = [len(t.to_bytes()) for _, t in tals]
        stamp_len = [len(TAL(s, None, [b""], True).to_bytes()) for s in stamps]
        longest = max(sizes, default=0)
        share = -(-sum(sizes) // n_rec)                     # ceiling division
        block = max(old_block, max(stamp_len) + longest + HEADROOM,
                    max(stamp_len) + share + HEADROOM)
        while True:
            per_record = [[TAL(s, None, [b""], True)] for s in stamps]
            free = [block - stamp_len[r] for r in range(n_rec)]
            cursor = 0                                      # spill pointer (moves forward)
            ok = True
            for (onset, tal), size in zip(tals, sizes):
                home = max(0, min(n_rec - 1, bisect_right(starts, onset) - 1))
                rec = home if free[home] >= size else None
                if rec is None:
                    r = max(home + 1, cursor)
                    while r < n_rec and free[r] < size:
                        r += 1
                    if r < n_rec:
                        rec, cursor = r, r
                    else:                                    # nothing ahead: look behind
                        r = home - 1
                        while r >= 0 and free[r] < size:
                            r -= 1
                        rec = r if r >= 0 else None
                if rec is None:
                    ok = False
                    break
                per_record[rec].append(tal)
                free[rec] -= size
            if ok:
                return per_record, block
            block = int(block * 1.5) + 2                   # rare: fragmentation, retry

    # ---- full rewrite (bigger or new annotation channel)
    def _rewrite(self, working: list[Annotation], expected: Counter, progress) -> None:
        h = self.header
        n_rec = h.complete_records
        if n_rec == 0:
            raise AnnotationError("the file has no complete data records")
        # time-keeping stamps: keep originals where they exist
        stamps: list[bytes] = []
        old_first = {b.record: b for b in self.blocks if b.channel == 0}
        for r in range(n_rec):
            b = old_first.get(r)
            if self.in_place_ok and b is not None and b.tals and b.tals[0].timekeeping:
                stamps.append(b.tals[0].onset)
            else:
                stamps.append(fmt_seconds(self.record_starts[r], True))
        starts = [_num(s) for s in stamps]
        per_record, need = self._pack(stamps, starts, working,
                                      2 * h.samples_per_record[h.annotation_signals[0]]
                                      if h.annotation_signals else 0)

        ann = h.annotation_signals
        fields = [[h.signal_raw[sum(SIG_FIELDS[:k]) * h.ns + w * i:
                                sum(SIG_FIELDS[:k]) * h.ns + w * (i + 1)]
                   for i in range(h.ns)] for k, w in enumerate(SIG_FIELDS)]
        old_sizes = [2 * n for n in h.samples_per_record]
        if ann:
            target = ann[0]
            new_block = max(old_sizes[target], need)
            new_block += new_block % 2
            fields[SPR_FIELD][target] = _fit(str(new_block // 2), 8)
            new_ns = h.ns
        else:
            target = h.ns
            new_block = max(DEFAULT_BLOCK, need)
            new_block += new_block % 2
            for k, w in enumerate(SIG_FIELDS):
                value = NEW_CHANNEL[k] if k != SPR_FIELD else str(new_block // 2)
                fields[k].append(_fit(value, w))
            new_ns = h.ns + 1

        fixed = bytearray(h.raw)
        fixed[HEADER_BYTES] = _fit(str(FIXED_HEADER * (new_ns + 1)), 8)
        fixed[N_SIGNALS] = _fit(str(new_ns), 4)
        fixed[N_RECORDS] = _fit(str(n_rec), 8)
        if not h.is_edfplus:      # becomes EDF+: structured patient / recording fields
            marker = b"EDF+C"
            code = fixed[PATIENT].decode("ascii", "replace").strip().replace(" ", "_") or "X"
            fixed[PATIENT] = _fit(f"{code[:74]} X X X", 80)
            date = (f"{h.start.day:02d}-{MONTHS[h.start.month - 1]}-{h.start.year:04d}"
                    if h.start else "X")
            fixed[RECORDING] = _fit(f"Startdate {date} X X X", 80)
            fixed[RESERVED] = marker.ljust(44, b" ")
        signal_header = b"".join(b"".join(col) for col in fields)
        header = bytes(fixed) + signal_header
        assert len(header) == FIXED_HEADER * (new_ns + 1)

        # channel byte ranges inside an old record
        offs, pos = [], 0
        for size in old_sizes:
            offs.append(pos)
            pos += size
        tmp = self.path.with_name(self.path.name + ".annotations.part")
        crc_src = 0
        try:
            with open(self.path, "rb") as src, open(tmp, "wb") as out:
                out.write(header)
                src.seek(h.header_bytes)
                for r in range(n_rec):
                    rec = src.read(h.record_size)
                    if len(rec) != h.record_size:
                        raise AnnotationError("unexpected end of file while rewriting")
                    block = b"".join(t.to_bytes() for t in per_record[r]).ljust(new_block, b"\x00")
                    parts = []
                    for i, size in enumerate(old_sizes):
                        chunk = rec[offs[i]:offs[i] + size]
                        if i in ann:
                            parts.append(block if i == target else bytes(size))
                        else:
                            crc_src = zlib.crc32(chunk, crc_src)
                            parts.append(chunk)
                    if target == h.ns:
                        parts.append(block)
                    out.write(b"".join(parts))
                    if progress and r % 2000 == 0:
                        progress(r, n_rec)
                out.flush()
                os.fsync(out.fileno())
            # verify: annotations and every byte of signal data
            check = AnnotationDoc.load(tmp)
            if Counter(a.signature() for a in check.annotations) != expected:
                raise AnnotationError("verification failed: annotations differ in the new file")
            nh = check.header
            new_offs, pos = [], 0
            for n in nh.samples_per_record:
                new_offs.append(pos)
                pos += 2 * n
            crc_new = 0
            data_channels = [i for i in range(h.ns) if i not in ann]
            with open(tmp, "rb") as f:
                f.seek(nh.header_bytes)
                for r in range(n_rec):
                    rec = f.read(nh.record_size)
                    for i in data_channels:
                        crc_new = zlib.crc32(rec[new_offs[i]:new_offs[i] + old_sizes[i]], crc_new)
            if crc_new != crc_src:
                raise AnnotationError("verification failed: signal data differs in the new file")
            if [nh.labels[i] for i in data_channels] != [h.labels[i] for i in data_channels]:
                raise AnnotationError("verification failed: channel names differ")
            os.replace(tmp, self.path)
        except BaseException:
            if tmp.exists():
                tmp.unlink()
            raise
        # the verification load *is* the new state: reuse it instead of reading again
        original = self.path
        check.header.path = original
        self.__dict__.update(check.__dict__)
        self.path = original
        if progress:
            progress(n_rec, n_rec)
