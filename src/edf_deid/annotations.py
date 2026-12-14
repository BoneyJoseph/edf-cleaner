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

import hashlib
import os
import stat
from bisect import bisect_right
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from functools import cached_property
from pathlib import Path

from . import core, storage
from .core import (
    FIXED_HEADER,
    HEADER_BYTES,
    MONTHS,
    N_RECORDS,
    N_SIGNALS,
    PATIENT,
    RECORDING,
    RESERVED,
    EDFFormatError,
    EDFHeader,
    _fit,
    read_header,
)
from .timing import Timeline, duration_of, timekeeper
from .timing import valid_number as _valid_number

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
    if not d.is_finite() or abs(d.adjusted()) > 24:
        raise AnnotationError("Invalid annotation time")
    neg = d < 0
    text = f"{d.copy_abs():f}"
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

@dataclass(slots=True)
class TAL:
    onset: bytes
    duration: bytes | None
    texts: list[bytes]
    timekeeping: bool = False

    def to_bytes(self) -> bytes:
        stamp = self.onset + (b"\x15" + self.duration if self.duration is not None else b"")
        return stamp + b"\x14" + b"".join(t + b"\x14" for t in self.texts) + b"\x00"


@dataclass(slots=True)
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


@dataclass(frozen=True, slots=True)
class Annotation:
    onset: Decimal                 # seconds from the start of the file
    duration: Decimal | None
    text: str
    key: tuple[int, int, int] | None = None    # (block, tal, text) for stored ones
    # for an edited annotation: its original (onset, duration). If the times were
    # not changed, they are not re-checked (recording systems sometimes store
    # annotations just past the end of the file, and those must stay editable)
    orig_times: tuple | None = field(default=None, compare=False)

    original_record: int | None = field(default=None, compare=False)

    def tal(self) -> TAL:
        return TAL(fmt_seconds(self.onset, True),
                   None if self.duration is None else fmt_seconds(self.duration, False),
                   [self.text.encode("utf-8")])

    def signature(self) -> tuple:
        dur = None if self.duration is None else self.duration.normalize()
        return (self.onset.normalize(), dur, self.text)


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
        if (len(parts) < 3 or parts[-1] or len(stamp) > 2
                or (len(stamp) == 2 and not stamp[1]) or not _valid_number(stamp[0], True)
                or any(b"\x15" in text for text in parts[1:])
                or (dur is not None and not _valid_number(dur, False))):
            return tals, True
        pos = end + 1
        texts = parts[1:-1]
        tals.append(TAL(stamp[0], dur, texts))
    # anything other than padding after the last entry is unreadable too
    return tals, any(raw[pos:])


class _Starts(Sequence):
    """O(1) storage for continuous timing, including millions of short records."""
    def __init__(self, count, phase, duration):
        self.count, self.phase, self.duration = count, phase, duration

    def __len__(self):
        return self.count

    def __getitem__(self, i):
        if isinstance(i, slice):
            return [self[j] for j in range(*i.indices(self.count))]
        if i < 0:
            i += self.count
        if not 0 <= i < self.count:
            raise IndexError(i)
        return self.phase + i * self.duration

    def __eq__(self, other):
        if isinstance(other, _Starts):
            return (self.count, self.phase, self.duration) == (
                other.count, other.phase, other.duration)
        return len(self) == len(other) and all(a == b for a, b in zip(self, other))


class _Blocks(Sequence):
    """Compact index. Most records only need their original onset spelling."""
    def __init__(self, header):
        self.h = header
        self.entries = []
        self.damaged = set()
        self.width = len(header.annotation_ranges)

    def __len__(self):
        return len(self.entries)

    def __getitem__(self, i):
        if isinstance(i, slice):
            return [self[j] for j in range(*i.indices(len(self)))]
        entry = self.entries[i]
        if isinstance(entry, Block):
            return entry
        if i < 0:
            i += len(self)
        record, channel = divmod(i, self.width)
        pos, size = self.h.annotation_ranges[channel]
        off = self.h.header_bytes + record * self.h.record_size + pos
        tals = [] if entry is None else [TAL(entry, None, [b""], True)]
        b = Block(record, channel, off, size, b"", tals)
        b.raw = b.to_bytes()
        return b

    def store(self, i, b):
        entry = b
        if b.unreadable:
            self.damaged.add(i)
        else:
            self.damaged.discard(i)
            if not b.tals:
                entry = None
            elif len(b.tals) == 1 and b.tals[0].timekeeping and b.tals[0].texts == [b""]:
                entry = b.tals[0].onset
        if i == len(self.entries):
            self.entries.append(entry)
        else:
            self.entries[i] = entry

    def capacity(self, i):
        entry = self.entries[i]
        if isinstance(entry, Block):
            return entry.size - entry.used()
        size = self.h.annotation_ranges[i % self.width][1]
        return size if entry is None else size - len(entry) - 3


def _entries(bi, block):
    for ti, t in enumerate(block.tals):
        first = int(t.timekeeping)
        if len(t.texts) <= first:
            continue
        onset = _num(t.onset)
        dur = None if t.duration is None else _num(t.duration)
        for xi in range(first, len(t.texts)):
            yield Annotation(onset, dur, t.texts[xi].decode("utf-8", "replace"),
                             (bi, ti, xi), original_record=block.record)


def _read_ranges(h, f, digest, *, out=None, replacements=None):
    """Hash contiguous spans once. Optionally replace annotation ranges as we go."""
    pos = h.header_bytes
    f.seek(pos)

    def signals(end):
        nonlocal pos
        while pos < end:
            chunk = storage.read_exact(f, min(end - pos, core.CHUNK_BYTES))
            digest.update(chunk)
            if out is not None:
                storage.write_exact(out, chunk)
            pos += len(chunk)

    for r in range(h.complete_records):
        base = h.header_bytes + r * h.record_size
        for channel, (start, size) in enumerate(h.annotation_ranges):
            signals(base + start)
            raw = storage.read_exact(f, size)
            pos += size
            if out is not None:
                storage.write_exact(out, replacements(r) if channel == 0 else bytes(size))
            yield base + start, channel == 0, raw
        if out is not None and not h.annotation_ranges:
            signals(base + h.record_size)
            storage.write_exact(out, replacements(r))
    signals(h.file_size)


@dataclass
class AnnotationDoc:
    path: Path
    header: EDFHeader
    blocks: Sequence[Block] = field(default_factory=list)
    record_starts: Sequence[Decimal] = field(default_factory=list)
    annotations: list[Annotation] = field(default_factory=list)
    record_duration: Decimal = Decimal(0)
    in_place_ok: bool = True
    note: str = ""
    unreadable_records: int = 0

    @classmethod
    def load(cls, path: str | os.PathLike, *, _signal_hash=None) -> "AnnotationDoc":
        h = read_header(path)
        h.validate_layout()
        if h.ns == len(h.annotation_signals):
            raise EDFFormatError("Event-only files require defining events and cannot be edited.")
        doc = cls(Path(path), h)
        doc.record_duration = duration_of(h.raw[core.RECORD_DURATION])
        if not h.annotation_signals:
            doc.in_place_ok = False
            doc.note = "This file has no annotation channel."
            doc.record_starts = _Starts(h.complete_records, Decimal(0), doc.record_duration)
            return doc
        interrupted = h.raw[RESERVED].startswith(b"EDF+D")
        timeline = Timeline(doc.record_duration, interrupted)
        missing, gaps = [], []
        blocks = doc.blocks = _Blocks(h)
        with open(h.path, "rb") as f:
            h.revision.check(h.path, f, header_length=h.header_bytes)
            source = (core.annotation_blocks(h, f) if _signal_hash is None
                      else _read_ranges(h, f, _signal_hash))
            for bi, (off, first, raw) in enumerate(source):
                record, channel = divmod(bi, blocks.width)
                # A timing-only record is the common case on long EEGs. Skip all
                # TAL object allocation when the exact canonical block matches.
                if first:
                    physical = raw.rstrip(b"\x00")
                    if (len(physical) < len(raw) and physical.endswith(b"\x14\x14")
                            and _valid_number(physical[:-2], True)):
                        stamp = physical[:-2]
                        onset = _num(stamp)
                        timeline.add(record, onset)
                        if interrupted:
                            gaps.append(onset)
                        blocks.entries.append(stamp)
                        continue
                tals, broken = parse_block(raw)
                b = Block(record, channel, off, len(raw), raw, tals, broken)
                if first:
                    if tals and tals[0].texts[:1] == [b""] and tals[0].duration is None:
                        onset = _num(timekeeper(raw))
                        timeline.add(record, onset)
                        tals[0].timekeeping = True
                        if interrupted:
                            gaps.append(onset)
                    elif interrupted:
                        raise EDFFormatError("Damaged time stamps in interrupted EDF+D recording")
                    else:
                        missing.append(bi)
                        b.unreadable = True
                blocks.store(bi, b)
                doc.annotations.extend(_entries(bi, b))
            h.revision.check(h.path, f)
        if interrupted:
            doc.record_starts = gaps
        else:
            if missing and not h.is_edfplus:
                doc.in_place_ok = False
                doc.note = "The annotation channel has no time stamps."
            elif timeline.phase is None:
                raise EDFFormatError("Cannot infer the fractional start without a valid time stamp")
            doc.record_starts = _Starts(h.complete_records, timeline.phase or Decimal(0),
                                        doc.record_duration)
            if doc.in_place_ok:
                for bi in missing:
                    b = blocks[bi]
                    stamp = fmt_seconds(doc.record_starts[b.record], True)
                    # Preserve readable text when the leading stamp is absent.
                    b.tals.insert(0, TAL(stamp, None, [b""], True))
                if missing:
                    # Inserting timekeepers shifted only the keys in repaired blocks.
                    doc.annotations = [a for a in doc.annotations if a.key[0] not in blocks.damaged]
                    for bi in sorted(blocks.damaged):
                        doc.annotations.extend(_entries(bi, blocks[bi]))
        doc.unreadable_records = len({i // blocks.width for i in blocks.damaged})
        return doc

    # ---- info for the UI
    @property
    def start(self) -> datetime | None:
        return self.header.start

    @cached_property
    def sample_rates(self):
        return tuple(sorted({Decimal(n) / self.record_duration
                             for i, n in enumerate(self.header.samples_per_record)
                             if i not in self.header.annotation_signals}))

    @property
    def display_digits(self):
        return 6 if self.sample_rates[-1] > 1000 else 3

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
        if not a.text.strip() or any(ord(c) < 32 and c not in "\t\n\r" for c in a.text):
            raise AnnotationError("Enter annotation text without control characters.")
        if not a.onset.is_finite() or (a.duration is not None and not a.duration.is_finite()):
            raise AnnotationError("Enter a finite time.")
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
        """Copy only edited blocks. The original parsed document stays immutable."""
        original = {a.key: a for a in self.annotations}
        keep, new = set(), []
        for a in working:
            self.validate(a)
            if a.key is None:
                new.append(a)
            elif a.key in keep or original.get(a.key) != a:
                raise AnnotationError("Stale or duplicate annotation. Reload this recording.")
            else:
                keep.add(a.key)
        if not self.in_place_ok:
            return "rewrite", None
        changes = {}
        width = self.blocks.width
        dirty = self.blocks.damaged | {k[0] for k in original.keys() - keep}

        def editable(i):
            if i not in changes:
                b = self.blocks[i]
                out = []
                for ti, t in enumerate(b.tals):
                    texts = [x for xi, x in enumerate(t.texts)
                             if (t.timekeeping and xi == 0) or (i, ti, xi) in keep]
                    if texts:
                        out.append(TAL(t.onset, t.duration, texts, t.timekeeping))
                changes[i] = Block(b.record, b.channel, b.offset, b.size, b.raw, out)
            return changes[i]

        free = {}
        for i in dirty:
            b = editable(i)
            free[i] = b.size - b.used()
            if free[i] < 0:
                return "rewrite", None

        def candidates(a):
            if a.original_record is not None:
                yield a.original_record
                return
            home = max(0, bisect_right(self.record_starts, a.onset) - 1)
            yield home
            n = len(self.record_starts)
            for step in range(1, max(home + 1, n - home)):
                if home + step < n:
                    yield home + step
                if home >= step:
                    yield home - step

        largest = max(size for _, size in self.header.annotation_ranges)
        for a in sorted(new, key=lambda a: a.onset):
            tal = a.tal()
            need = len(tal.to_bytes())
            if need > largest:
                return "rewrite", None
            for rec in candidates(a):
                for bi in range(rec * width, rec * width + width):
                    room = free[bi] if bi in free else self.blocks.capacity(bi)
                    if room >= need:
                        editable(bi).tals.append(tal)
                        free[bi] = room - need
                        break
                else:
                    continue
                break
            else:
                return "rewrite", None
        return "in-place", [b for _, b in sorted(changes.items()) if b.to_bytes() != b.raw]

    def save(self, working: list[Annotation], progress=None, *, confirm=None) -> str:
        """Plan once on the worker. Optional GUI confirmation precedes every mutation."""
        work = tuple(working)
        mode, changed = self.plan(work)
        if confirm is not None and not confirm(mode):
            return "cancelled"
        if mode == "rewrite":
            self._rewrite(work, progress)
            return mode

        h = self.header
        writes, updated = [], {}
        for b in changed:
            bi = b.record * self.blocks.width + b.channel
            raw = b.to_bytes()
            tals, broken = parse_block(raw)
            if not b.channel:
                if _num(timekeeper(raw)) != self.record_starts[b.record]:
                    raise AnnotationError("Proposed edit would change a record time.")
                tals[0].timekeeping = True
            if broken:
                raise AnnotationError("The proposed annotation block is invalid.")
            updated[bi] = Block(b.record, b.channel, b.offset, b.size, raw, tals)
            writes.append((b.offset, b.raw, raw))
        entries = [a for a in self.annotations if a.key[0] not in updated]
        for bi, b in updated.items():
            entries.extend(_entries(bi, b))
        entries.sort(key=lambda a: a.key)
        if Counter(a.signature() for a in work) != Counter(a.signature() for a in entries):
            raise AnnotationError("Proposed changes could not be verified.")
        if writes:
            self._commit_ranges(writes)
            for bi, b in updated.items():
                self.blocks.store(bi, b)
            self.annotations = entries
            self.unreadable_records = 0
        else:
            h.revision.check(self.path)
        return mode

    def _commit_ranges(self, writes):
        """Hold originals in memory until flush and read-back finish. Roll back on error."""
        h = self.header
        with storage.source(self.path, h.revision, writable=True) as f:
            for offset, original, _ in writes:
                f.seek(offset)
                if storage.read_exact(f, len(original)) != original:
                    raise AnnotationError("An annotation changed on disk. Reload the file.")
            h.revision.check(self.path, f, header_length=h.header_bytes)
            attempted = 0
            try:
                for offset, _, new in writes:
                    f.seek(offset)
                    attempted += 1
                    storage.write_exact(f, new)
                storage.sync(f)
                h.revision.check(self.path, f, after_write=True)
                for offset, _, new in writes:
                    f.seek(offset)
                    if storage.read_exact(f, len(new)) != new:
                        raise AnnotationError("Read-back of the saved annotations failed.")
            except BaseException as e:
                try:
                    for offset, original, _ in writes[:attempted]:
                        f.seek(offset)
                        storage.write_exact(f, original)
                    storage.sync(f)
                    for offset, original, _ in writes[:attempted]:
                        f.seek(offset)
                        if storage.read_exact(f, len(original)) != original:
                            raise OSError("Recovery verification failed")
                except BaseException as recovery:
                    raise core.WriteFailure(
                        f"Save failed ({e}). Recovery also failed ({recovery}). The file "
                        "may be partly changed. Restore from a verified backup.", True) from e
                raise
            owner = os.fstat(f.fileno())
        # Windows may only finalize mtime on closing the last write handle.
        st = self.path.stat()
        if not os.path.samestat(st, owner) or st.st_size != h.file_size:
            raise core.WriteFailure("File changed after saving. Reopen and verify it.", True)
        h.revision = storage.Revision.capture(st, h.raw + h.signal_raw)

    def _stamp(self, r):
        if self.in_place_ok:
            entry = self.blocks.entries[r * self.blocks.width]
            return entry.tals[0].onset if isinstance(entry, Block) else entry
        return fmt_seconds(self.record_starts[r], True)

    def _pack(self, working):
        """Pin existing events, including pre-interval stimuli, to their record.

        Only new events spill across records. Empty records cost no TAL objects.
        """
        n = len(self.record_starts)
        largest_stamp = max(len(self._stamp(r)) for r in range(n)) + 3
        pinned, fresh = {}, []
        for a in working:
            if a.key is not None:
                bi, ti, xi = a.key
                b = self.blocks[bi]
                t = b.tals[ti]
                data = TAL(t.onset, t.duration, [t.texts[xi]]).to_bytes()
                pinned.setdefault(b.record, bytearray()).extend(data)
            elif a.original_record is not None:
                pinned.setdefault(a.original_record, bytearray()).extend(a.tal().to_bytes())
            else:
                fresh.append((a.onset, a.tal().to_bytes()))
        fresh.sort(key=lambda item: item[0])
        peak = max((len(v) for v in pinned.values()), default=0)
        largest = max((len(data) for _, data in fresh), default=0)
        total = sum(map(len, pinned.values())) + sum(len(data) for _, data in fresh)
        limit = max(peak, largest, (total + n - 1) // n) + HEADROOM
        if self.header.annotation_ranges:
            limit = max(limit, self.header.annotation_ranges[0][1] - largest_stamp)
        while True:
            slots = {r: bytearray(data) for r, data in pinned.items()}
            cursor = 0
            for onset, data in fresh:
                home = max(0, bisect_right(self.record_starts, onset) - 1)
                r = home
                if len(slots.get(r, b"")) + len(data) > limit:
                    r = cursor
                    while r < n and len(slots.get(r, b"")) + len(data) > limit:
                        r += 1
                    if r == n:
                        break
                    cursor = r
                slots.setdefault(r, bytearray()).extend(data)
            else:
                return slots, largest_stamp + limit
            limit = (limit * 3) // 2 + 2

    def _rewrite(self, working, progress) -> None:
        h = self.header
        h.validate_layout()
        n_rec = h.complete_records
        per_record, need = self._pack(working)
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

        def replacement(r):
            if progress and r % 2000 == 0:
                progress(r, n_rec)
            stamp = self._stamp(r) + b"\x14\x14\x00"
            return (stamp + per_record.get(r, b"")).ljust(new_block, b"\x00")

        # Read each file once. Each signal span is hashed as a contiguous range.
        source_hash, target_hash = hashlib.sha256(), hashlib.sha256()
        expected = Counter(a.signature() for a in working)
        pinned = Counter()
        for a in working:
            record = self.blocks[a.key[0]].record if a.key is not None else a.original_record
            if record is not None:
                pinned[(record, a.signature())] += 1
        with storage.temporary_sibling(self.path) as (tmp, out):
            with storage.source(self.path, h.revision, writable=True) as src:
                h.revision.check(self.path, src, header_length=h.header_bytes)
                storage.write_exact(out, header)
                for bi, (_, _, old) in enumerate(_read_ranges(
                        h, src, source_hash, out=out, replacements=replacement)):
                    if old != self.blocks[bi].raw:
                        raise AnnotationError("Source annotations changed. Reload before saving.")
                storage.sync(out)
                owner = os.fstat(out.fileno())
                out.close()
                check = AnnotationDoc.load(tmp, _signal_hash=target_hash)
                nh = check.header
                if (nh.raw + nh.signal_raw != header or nh.complete_records != n_rec
                        or nh.file_size != len(header) + n_rec * nh.record_size
                        or check.unreadable_records or check.record_starts != self.record_starts
                        or Counter(a.signature() for a in check.annotations) != expected):
                    raise AnnotationError("Verification failed for recording layout, timing or events.")
                actual = Counter((a.original_record, a.signature()) for a in check.annotations)
                if pinned - actual:
                    raise AnnotationError("Verification failed. An event moved to a different record.")
                if source_hash.digest() != target_hash.digest():
                    raise AnnotationError("Verification failed. Signal data changed.")
                if not os.path.samestat(owner, tmp.lstat()):
                    raise AnnotationError("Temporary file changed during verification.")
                h.revision.check(self.path, src, header_length=h.header_bytes)
                if os.name != "nt":
                    os.chmod(tmp, stat.S_IMODE(os.fstat(src.fileno()).st_mode) & 0o777)
            # Windows requires closed handles for replacement.
            nh.revision.check(tmp)
            h.revision.check(self.path)
            os.replace(tmp, self.path)
        check.path = check.header.path = self.path
        self.__dict__.update(check.__dict__)
        if progress:
            progress(n_rec, n_rec)
