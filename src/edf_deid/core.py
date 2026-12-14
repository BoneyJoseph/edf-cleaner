"""Core EDF/EDF+ de-identification engine (no GUI code here).

Every header field is handled as raw bytes at a fixed offset, so field lengths
can never shift. Each input layout is checked before modification.

EDF header layout (first 256 bytes):

    offset  len  field
    0       8    version ("0")
    8       80   local patient identification
    88      80   local recording identification
    168     8    start date  dd.mm.yy
    176     8    start time  hh.mm.ss
    184     8    number of bytes in header
    192     44   reserved ("EDF+C" / "EDF+D" for EDF+)
    236     8    number of data records (-1 = unknown)
    244     8    duration of a data record (s)
    252     4    number of signals (ns)

Then ns * 256 bytes of per-signal fields (label, transducer, ..., samples per
record, reserved).
"""

from __future__ import annotations

import hashlib
import os
import re
import struct
import sys
import tempfile
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from functools import cached_property
from pathlib import Path
from typing import Callable, Iterable

from . import storage
from .timing import EDFFormatError, Timeline, duration_of, timekeeper

# --- constants --------------------------------------------------------------

FIXED_HEADER = 256
PATIENT = slice(8, 88)
RECORDING = slice(88, 168)
STARTDATE = slice(168, 176)
STARTTIME = slice(176, 184)
HEADER_BYTES = slice(184, 192)
RESERVED = slice(192, 236)
N_RECORDS = slice(236, 244)
RECORD_DURATION = slice(244, 252)
N_SIGNALS = slice(252, 256)

#: EDF stores a 2-digit year; the spec maps 85-99 -> 1985-1999, 00-84 -> 2000-2084.
MIN_YEAR, MAX_YEAR = 1985, 2084
MONTHS = ("JAN", "FEB", "MAR", "APR", "MAY", "JUN",
          "JUL", "AUG", "SEP", "OCT", "NOV", "DEC")
ANNOTATION_LABELS = {"EDF Annotations"}
EDF_EXTENSIONS = {".edf"}
DEFAULT_COPY_SUFFIX = "_deid"
#: EDF+ patient field is "<code> <sex> <birthdate> <name>" -> "<id> X X X"
MAX_SUBJECT_ID_LEN = 80 - len(" X X X")


class WriteFailure(Exception):
    """Something failed after writing had started.

    `original_changed` is True when the original file may already be partly
    rewritten (overwrite mode). In copy mode the original is never touched and
    an unfinished copy is deleted, so it is always False there."""

    def __init__(self, message: str, original_changed: bool):
        super().__init__(message)
        self.original_changed = original_changed


# --- header parsing ---------------------------------------------------------

@dataclass
class EDFHeader:
    path: Path
    file_size: int
    raw: bytes                  # first 256 bytes, unmodified
    ns: int
    header_bytes: int
    n_records: int
    labels: list[str]
    samples_per_record: list[int]
    is_edfplus: bool
    start: datetime | None      # None if the stored date/time is unreadable
    start_error: str | None = None
    signal_raw: bytes = b""     # per-channel header (ns * 256 bytes), unmodified

    revision: storage.Revision | None = None

    @property
    def signal_reserved_offset(self) -> int:
        """File offset of the per-channel 'reserved' fields (32 bytes each), which
        come last in the per-channel header, after label, transducer, physical
        dimension, physical/digital min/max, prefiltering and samples per record."""
        return FIXED_HEADER + self.ns * (16 + 80 + 8 * 5 + 80 + 8)

    @cached_property
    def record_size(self) -> int:
        """Bytes per data record (EDF samples are 2-byte integers)."""
        return 2 * sum(self.samples_per_record)

    @cached_property
    def annotation_signals(self) -> list[int]:
        return [i for i, lab in enumerate(self.labels) if lab in ANNOTATION_LABELS]

    @cached_property
    def complete_records(self) -> int:
        """Physical, complete records. Never hide bytes based on a stale count."""
        return (self.file_size - self.header_bytes) // self.record_size if self.record_size else 0

    @cached_property
    def tail(self) -> int:
        return (self.file_size - self.header_bytes) % self.record_size if self.record_size else 0

    def validate_layout(self, *, allow_annotation_tail=False):
        if self.record_size <= 0 or any(n <= 0 for n in self.samples_per_record):
            raise EDFFormatError("Invalid or empty signal layout")
        physical = self.complete_records + bool(self.tail)
        if self.n_records != -1 and self.n_records != physical:
            raise EDFFormatError(f"Record count mismatch. Header declares {self.n_records}, "
                                 f"file contains {self.complete_records} complete records "
                                 f"and {self.tail} trailing bytes.")
        if self.tail:
            # Legacy exports sometimes end during padding of the final annotation.
            # A length-preserving scrub may handle that case, never a rewrite.
            if (not allow_annotation_tail or self.ns - 1 not in self.annotation_signals
                    or self.tail <= self.record_size - 2 * self.samples_per_record[-1]):
                raise EDFFormatError("Incomplete last record. No samples will be discarded.")
        if self.is_edfplus and not self.annotation_signals:
            raise EDFFormatError("EDF+ recording has no annotation timekeeping channel")
        if not physical:
            raise EDFFormatError("No data records are present")

    @cached_property
    def annotation_ranges(self):
        start, spans = 0, []
        for i, n in enumerate(self.samples_per_record):
            if i in self.annotation_signals:
                spans.append((start, n * 2))
            start += n * 2
        return tuple(spans)


def _ascii_field(raw: bytes, name: str) -> str:
    try:
        return raw.decode("ascii")
    except UnicodeDecodeError:
        raise EDFFormatError(f"{name} field contains non-ASCII bytes") from None


def _int_field(raw: bytes, name: str) -> int:
    text = _ascii_field(raw, name).strip()
    if not re.fullmatch(r"[+-]?[0-9]+", text):
        raise EDFFormatError(f"{name} field is not an integer: {text!r}")
    return int(text)


def two_digit_year(yy: int) -> int:
    return 1900 + yy if yy >= 85 else 2000 + yy


def _clock(raw):
    text = raw[STARTTIME].decode("ascii", "replace").strip()
    try:
        hh, mm, ss = map(int, text.split("."))
        return datetime(2000, 1, 1, hh, mm, ss).time()
    except ValueError:
        raise ValueError("unreadable start time") from None


def _date(raw, is_edfplus):
    try:
        day, month, yy = map(int, raw[STARTDATE].decode("ascii", "replace").strip().split("."))
        if not 0 <= yy < 100:
            raise ValueError
        year = two_digit_year(yy)
        if is_edfplus:
            rec = raw[RECORDING].decode("ascii", "replace").split()
            if len(rec) >= 2 and rec[0] == "Startdate":
                recorded = _parse_edfplus_date(rec[1])
                if recorded and (recorded.day, recorded.month) == (day, month):
                    year = recorded.year
        return date(year, month, day)
    except ValueError:
        raise ValueError("unreadable start date") from None


def parse_start(raw: bytes, is_edfplus: bool) -> datetime:
    return datetime.combine(_date(raw, is_edfplus), _clock(raw))


def read_header(path: str | os.PathLike) -> EDFHeader:
    """Read and validate an EDF/EDF+ header. Raises EDFFormatError."""
    path = Path(path)
    with open(path, "rb") as f:
        return _read_header(path, f)


def _read_header(path, f):
    f.seek(0)
    stat = os.fstat(f.fileno())
    size = stat.st_size
    raw = f.read(FIXED_HEADER)
    if len(raw) < FIXED_HEADER:
        raise EDFFormatError("file is shorter than an EDF header (256 bytes)")
    if raw[0:8] != b"0       ":
        if raw[0:1] == b"\xff":
            raise EDFFormatError("this is a BDF file (24-bit), not EDF")
        raise EDFFormatError("not an EDF file (version field is not '0')")
    ns = _int_field(raw[N_SIGNALS], "number of signals")
    header_bytes = _int_field(raw[HEADER_BYTES], "header size")
    n_records = _int_field(raw[N_RECORDS], "number of records")
    if ns < 1 or ns > 4096:
        raise EDFFormatError(f"implausible number of signals: {ns}")
    if header_bytes != FIXED_HEADER * (ns + 1):
        raise EDFFormatError(
            f"header size {header_bytes} does not match {ns} signals")
    if size < header_bytes:
        raise EDFFormatError("file is truncated inside the header")
    sig = f.read(header_bytes - FIXED_HEADER)
    if len(sig) != header_bytes - FIXED_HEADER:
        raise EDFFormatError("Incomplete signal header")
    revision = storage.Revision.capture(stat, raw + sig)
    revision.check(path, f)
    labels = [_ascii_field(sig[16 * i:16 * (i + 1)], "signal label").strip()
              for i in range(ns)]
    spr_off = ns * (16 + 80 + 8 + 8 + 8 + 8 + 8 + 80)
    spr = [_int_field(sig[spr_off + 8 * i: spr_off + 8 * (i + 1)],
                      "samples per record") for i in range(ns)]
    if any(n < 0 for n in spr):
        raise EDFFormatError("negative samples-per-record value")

    reserved = raw[RESERVED].decode("ascii", "replace")
    is_plus = reserved.startswith("EDF+C") or reserved.startswith("EDF+D")

    try:
        start, err = parse_start(raw, is_plus), None
    except ValueError as e:
        start, err = None, str(e)

    return EDFHeader(path, size, raw, ns, header_bytes, n_records, labels,
                     spr, is_plus, start, err, signal_raw=sig, revision=revision)


# --- new field values -------------------------------------------------------

def validate_subject_id(subject_id: str) -> str:
    """Return the cleaned subject ID or raise ValueError with a readable message."""
    sid = subject_id.strip()
    bad = sorted({c for c in sid if not (32 <= ord(c) <= 126)})
    if bad:
        raise ValueError("Subject ID may only contain plain ASCII characters "
                         f"(not {' '.join(bad)!s})")
    if len(sid) > MAX_SUBJECT_ID_LEN:
        raise ValueError(f"Subject ID is longer than {MAX_SUBJECT_ID_LEN} characters")
    return sid


def _fit(text: str, width: int) -> bytes:
    data = text.encode("ascii")
    if len(data) > width:
        raise ValueError(f"value {text!r} does not fit in {width} bytes")
    return data.ljust(width, b" ")


def edfplus_date(d: date) -> str:
    return f"{d.day:02d}-{MONTHS[d.month - 1]}-{d.year:04d}"


#: HIPAA Safe Harbor: ages of 90 and over must not be given exactly
MAX_EXACT_AGE = 89


def build_patient_field(subject_id: str, is_edfplus: bool,
                        sex: str = "X", birthdate: str = "X") -> bytes:
    """EDF+: "<code> <sex> <birthdate> <name>" with the name always "X"."""
    if is_edfplus:
        code = subject_id.replace(" ", "_") or "X"
        return _fit(f"{code} {sex} {birthdate} X", 80)
    return _fit(subject_id, 80)


def _parse_edfplus_date(text: str) -> date | None:
    try:
        d, m, y = text.split("-")
        return date(int(y), MONTHS.index(m.upper()) + 1, int(d))
    except ValueError:
        return None


def age_on(birth: date, day: date) -> int:
    return day.year - birth.year - ((day.month, day.day) < (birth.month, birth.day))


def research_subfields(h: "EDFHeader", new_start: datetime,
                       keep_sex: bool, keep_age: bool) -> tuple[str, str]:
    """Sex and a *shifted* birthdate for the EDF+ patient field.

    The birthdate moves by the same number of days as the recording date, so
    the age at recording stays exact while the real birthdate is hidden.
    Ages of 90+ (or unknown dates) become "X"."""
    sex = birth = "X"
    parts = h.raw[PATIENT].decode("ascii", "replace").split()
    if keep_sex and len(parts) > 1 and parts[1].upper() in ("M", "F"):
        sex = parts[1].upper()
    if keep_age and len(parts) > 2 and h.start is not None:
        bd = _parse_edfplus_date(parts[2])
        if bd is not None and bd <= h.start.date():
            age = age_on(bd, h.start.date())
            if age <= MAX_EXACT_AGE and new_start.date() != h.start.date():
                try:
                    birth = edfplus_date(bd + (new_start.date() - h.start.date()))
                except (OverflowError, ValueError):
                    birth = "X"
    return sex, birth


def build_recording_field(new_start: datetime, is_edfplus: bool) -> bytes:
    if is_edfplus:
        return _fit(f"Startdate {edfplus_date(new_start.date())} X X X", 80)
    return _fit("", 80)


def check_year(d: date | datetime) -> None:
    if not MIN_YEAR <= d.year <= MAX_YEAR:
        raise ValueError(f"EDF dates must be between {MIN_YEAR} and {MAX_YEAR} "
                         f"(got {d.year})")


# --- annotations (EDF+ TALs) ------------------------------------------------

def _count_tal_texts(block: bytes) -> int:
    n = 0
    for tal in block.rstrip(b"\x00").split(b"\x00"):
        if not tal:
            continue
        parts = tal.split(b"\x14")
        n += sum(1 for p in parts[1:] if p.strip())
    return n


CHUNK_BYTES = 8 * 1024 * 1024
# Above this gap, a sparse read avoids transferring megabytes of waveform for
# each 120-byte timestamp. Small records are still grouped for network drives.
SPARSE_GAP = 256 * 1024


def _annotation_spans(h: EDFHeader) -> Iterable[tuple[int, int, bool, bool]]:
    size = h.record_size
    offsets = h.annotation_ranges
    if not offsets:
        return
    for r in range(h.complete_records + bool(h.tail)):
        base = h.header_bytes + r * size
        for k, (start, full) in enumerate(offsets):
            length = min(full, h.file_size - base - start)
            if length > 0:
                yield base + start, length, k == 0, length < full


def annotation_blocks(h, f):
    """Yield one bounded group at a time, or seek directly across wide records."""
    def emit():
        start = group[0][0]
        f.seek(start)
        buf = storage.read_exact(f, group[-1][0] + group[-1][1] - start)
        for offset, length, first, _ in group:
            yield offset, first, buf[offset - start:offset - start + length]

    group = []
    for span in _annotation_spans(h):
        offset, length, *_ = span
        if group and (offset + length - group[0][0] > CHUNK_BYTES
                      or offset - group[-1][0] - group[-1][1] >= SPARSE_GAP
                      or len(group) >= 8192):
            yield from emit()
            group.clear()
        group.append(span)
    if group:
        yield from emit()


class _Scrub:
    """One streaming validator shared by removal, copy and verification."""
    def __init__(self, h):
        if len(h.annotation_signals) == h.ns:
            raise EDFFormatError("Cannot remove defining events from annotation-only records")
        self.h = h
        self.timeline = Timeline(duration_of(h.raw[RECORD_DURATION]),
                                 h.raw[RESERVED].startswith(b"EDF+D"))
        self.count = 0
        self.digest = hashlib.sha256()

    def process(self, off, first, old):
        self.count += _count_tal_texts(old)
        new = b""
        if first:
            try:
                onset = timekeeper(old)
            except EDFFormatError:
                if self.h.is_edfplus:
                    raise
            else:
                if self.h.is_edfplus:
                    r = (off - self.h.header_bytes) // self.h.record_size
                    self.timeline.add(r, Decimal(onset.decode("ascii")))
                new = onset + b"\x14\x14\x00"
        clean = new.ljust(len(old), b"\x00")
        self.digest.update(clean)
        return clean


def _annotation_pass(h: EDFHeader, scrub: bool, *, stream=None, patch_log=None):
    """Public diagnostic form returns patches. Production streams into a bounded log."""
    h.validate_layout(allow_annotation_tail=True)
    if stream is None:
        with open(h.path, "rb") as f:
            h.revision.check(h.path, f, header_length=h.header_bytes)
            result = _annotation_pass(h, scrub, stream=f, patch_log=patch_log)
            h.revision.check(h.path, f)
            return result
    cleaner = _Scrub(h) if scrub and h.annotation_signals else None
    count, patches = 0, []
    for off, first, old in annotation_blocks(h, stream):
        if cleaner is None:
            count += _count_tal_texts(old)
            continue
        new = cleaner.process(off, first, old)
        if new != old:
            if patch_log is None:
                patches.append((off, new))
            else:
                patch_log.append(off, old, new)
    if patch_log is not None and cleaner:
        patch_log.digest = cleaner.digest.digest()
    return (cleaner.count if cleaner else count), patches


def count_annotations(h: EDFHeader) -> int:
    return _annotation_pass(h, scrub=False)[0] if h.annotation_signals else 0


class _Patches:
    """Store sanitized bytes and source hashes only. Bound RAM on dense files."""
    prefix = struct.Struct("<QI32s")
    digest = None

    def __init__(self, stream):
        self.stream = stream

    def append(self, offset, old, new):
        self.stream.write(self.prefix.pack(offset, len(new), hashlib.sha256(old).digest()))
        self.stream.write(new)

    def __iter__(self):
        self.stream.seek(0)
        while info := self.stream.read(self.prefix.size):
            offset, size, digest = self.prefix.unpack(info)
            yield offset, digest, storage.read_exact(self.stream, size)


def _verify_annotations(h, expected):
    # Hash *all* physical annotation ranges, including originally empty ones.
    actual = hashlib.sha256()
    with open(h.path, "rb") as f:
        for _, _, data in annotation_blocks(h, f):
            actual.update(data)
    if actual.digest() != expected:
        raise EDFFormatError("Annotation verification failed. Do not share this file.")


def _stream_body(h, src, *, dst=None, cleaner=None, digest=None, signal_only=False):
    """Copy and/or hash in bounded chunks, inserting only sanitized annotation data."""
    src.seek(h.header_bytes)
    pos = h.header_bytes

    def transfer(end):
        nonlocal pos
        while pos < end:
            chunk = storage.read_exact(src, min(CHUNK_BYTES, end - pos))
            if digest is not None:
                digest.update(chunk)
            if dst is not None:
                storage.write_exact(dst, chunk)
            pos += len(chunk)

    if cleaner or signal_only:
        for off, size, first, _ in _annotation_spans(h):
            transfer(off)
            old = storage.read_exact(src, size)
            pos += size
            if cleaner:
                clean = cleaner.process(off, first, old)
                storage.write_exact(dst, clean)
                if digest is not None:
                    digest.update(clean)
    transfer(h.file_size)


# --- batch planning and execution ----------------------------------------

@dataclass
class Options:
    subject_id: str = ""
    target_date: date = date(2000, 1, 1)
    date_mode: str = "fixed"            # "fixed" | "shift"
    clear_time: bool = False
    remove_annotations: bool = False
    keep_sex: bool = False              # EDF+ only
    keep_age: bool = False              # EDF+ only: shifted birthdate
    make_copy: bool = False             # False = overwrite originals in place
    recursive: bool = False
    copy_suffix: str = DEFAULT_COPY_SUFFIX
    verify_all: bool = False
    neutral_names: bool = False


@dataclass(slots=True, frozen=True)
class HeaderSummary:
    """Only the fixed header is needed to pre-encode batch changes."""
    raw: bytes
    is_edfplus: bool
    start: datetime | None
    revision: storage.Revision


@dataclass
class PlanItem:
    path: Path
    header: HeaderSummary | None = None
    destination: Path | None = None
    warnings: list[str] = field(default_factory=list)
    new_start: datetime | None = None
    error: str | None = None


@dataclass
class FileResult:
    source: Path
    output: Path | None = None
    annotations_found: int = 0      # counted only when annotations are removed
    annotation_channel: bool = False  # file has an 'EDF Annotations' channel
    annotations_removed: int = 0
    error: str | None = None
    warnings: list[str] = field(default_factory=list)
    changed: bool = False   # failed, and the original may be partly rewritten


@dataclass
class BatchResult:
    files: list[FileResult] = field(default_factory=list)
    aborted: str | None = None
    cancelled: bool = False
    total: int = 0

    @property
    def ok(self) -> list[FileResult]:
        return [f for f in self.files if f.error is None]

    @property
    def failed(self) -> list[FileResult]:
        return [f for f in self.files if f.error is not None]


def output_path_for(src: Path, opts: Options) -> Path:
    if not opts.make_copy:
        return src
    return src.with_name(f"{src.stem}{opts.copy_suffix}{src.suffix}")


def find_edf_files(folder: str | os.PathLike, opts: Options) -> list[Path]:
    folder = Path(folder)
    it = folder.rglob("*") if opts.recursive else folder.iterdir()
    files = []
    for p in it:
        if p.suffix.lower() not in EDF_EXTENSIONS or not p.is_file():
            continue
        if opts.make_copy and p.stem.casefold().endswith(opts.copy_suffix.casefold()):
            continue  # don't de-identify our own earlier copies again
        files.append(p)
    return sorted(files)


def plan(files: list[Path], opts: Options, *, should_stop=None, reviewed=None):
    """Pre-encode all fixed headers and reject conflicting destinations before a write."""
    check_year(opts.target_date)
    validate_subject_id(opts.subject_id)
    if opts.date_mode not in ("shift", "fixed"):
        raise ValueError("Unknown date mode")
    if opts.neutral_names and not opts.make_copy:
        raise ValueError("Neutral names require copy mode.")
    if opts.make_copy and (not opts.copy_suffix or any(c in opts.copy_suffix for c in "/\\:")):
        raise ValueError("Invalid copy suffix")
    items, inputs, destinations, dates = [], set(), set(), {}
    for n, p in enumerate(files, 1):
        if should_stop and should_stop():
            return items, "Cancelled"
        p = Path(p)
        item = PlanItem(p)
        items.append(item)
        if opts.make_copy:
            dst = (p.with_name(f"recording_{n:06d}{opts.copy_suffix}.edf")
                   if opts.neutral_names else output_path_for(p, opts))
            item.destination = dst
            key = str(dst.resolve()).casefold()
            if key in destinations or os.path.lexists(dst):
                return items, f"Output already exists or collides with another file: {dst.name}"
            destinations.add(key)
        try:
            h = read_header(p)
            if reviewed is not None and reviewed.get(p) != h.revision:
                return items, f"{p.name} changed since selection. Scan again."
            h.validate_layout(allow_annotation_tail=opts.remove_annotations)
            if opts.remove_annotations and h.annotation_signals:
                _Scrub(h)  # reject event-only recordings and invalid durations early
            if h.tail:
                item.warnings.append("Incomplete final annotation block. All present bytes "
                                     "will be checked. Review this recording separately.")
            if not opts.make_copy and p.is_symlink():
                raise EDFFormatError("Select the recording directly to overwrite it")
            identity = (h.revision.device, h.revision.inode) if h.revision.inode else p.resolve()
            if identity in inputs:
                return items, f"Duplicate input or file alias: {p.name}"
            inputs.add(identity)
            item.header = HeaderSummary(h.raw, h.is_edfplus, h.start, h.revision)
        except (ValueError, OSError) as e:
            if reviewed is not None or opts.date_mode == "shift":
                return items, f"File unavailable or unreadable: {p.name} ({e})"
            item.error = str(e)
            continue
        try:
            dates[p] = _date(h.raw, h.is_edfplus)
        except ValueError:
            if opts.date_mode == "shift":
                return items, f"Shift needs every original date. Date unreadable in {p.name}"
            item.warnings.append("Unreadable date replaced with the target date.")
    delta = opts.target_date - min(dates.values()) if dates and opts.date_mode == "shift" else None
    for item in items:
        if item.error:
            continue
        if should_stop and should_stop():
            return items, "Cancelled"
        h = item.header
        t = datetime.min.time()
        if not opts.clear_time:
            try:
                t = _clock(h.raw)
            except ValueError:
                item.warnings.append("Unreadable start time reset to midnight.")
        try:
            day = dates[item.path] + delta if delta is not None else opts.target_date
            item.new_start = datetime.combine(day, t)
            check_year(day)
            if dates.get(item.path) == day:
                item.warnings.append("Recording date unchanged." +
                                     (" Birthdate removed because the shift is zero."
                                      if opts.keep_age and h.is_edfplus else ""))
            new_header_block(h, item.new_start, opts)
        except (ValueError, OverflowError) as e:
            return items, f"{item.path.name}: {e}"
    return items, None


def new_header_block(h: EDFHeader, new_start: datetime, opts: Options) -> bytes:
    sid = validate_subject_id(opts.subject_id)
    block = bytearray(h.raw)
    sex, birth = research_subfields(h, new_start, opts.keep_sex, opts.keep_age)
    if h.is_edfplus and birth != "X" and len(sid) > 64:
        raise ValueError("Use a subject ID of 64 characters or fewer with a shifted birthdate.")
    block[PATIENT] = build_patient_field(sid, h.is_edfplus, sex, birth)
    block[RECORDING] = build_recording_field(new_start, h.is_edfplus)
    # reserved field: EDF+ keeps exactly its 'EDF+C' / 'EDF+D' marker (it says
    # whether the recording has gaps); any vendor text after it, or anything in
    # a plain EDF file's reserved field, is blanked.
    marker = h.raw[RESERVED][:5] if h.is_edfplus else b""
    block[RESERVED] = marker.ljust(44, b" ")
    s = new_start
    block[STARTDATE] = f"{s.day:02d}.{s.month:02d}.{s.year % 100:02d}".encode()
    block[STARTTIME] = f"{s.hour:02d}.{s.minute:02d}.{s.second:02d}".encode()
    # (only the date really changes: new_start keeps the original time of day
    # unless the CLI's --clear-time was used; an unreadable time becomes 00.00.00)
    assert len(block) == FIXED_HEADER
    return bytes(block)


def new_signal_header(h: EDFHeader) -> bytes:
    """Per-channel header with only the 32-byte 'reserved' fields blanked.
    Channel labels, transducer, units, ranges, filters and samples per record
    are copied byte for byte."""
    keep = h.signal_reserved_offset - FIXED_HEADER
    out = h.signal_raw[:keep] + b" " * (32 * h.ns)
    assert len(out) == len(h.signal_raw)
    return out


def _annotation_patches(h: EDFHeader) -> list[tuple[int, bytes]]:
    return _annotation_pass(h, scrub=True)[1] if h.annotation_signals else []


def stamp_file_times(path: Path, when: float | None = None) -> None:
    """Set modified/accessed (and on Windows, created) time to `when`
    (default: now), so files show when they were de-identified rather than
    when they were recorded."""
    os.utime(path, None if when is None else (when, when))
    if sys.platform == "win32":
        _set_windows_creation_time(path, when)


def _set_windows_creation_time(path: Path, when: float | None) -> None:
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD,
                                wintypes.HANDLE]
    k32.CreateFileW.restype = wintypes.HANDLE
    pft = ctypes.POINTER(wintypes.FILETIME)
    k32.SetFileTime.argtypes = [wintypes.HANDLE, pft, pft, pft]
    k32.SetFileTime.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = [wintypes.HANDLE]

    FILE_WRITE_ATTRIBUTES, OPEN_EXISTING = 0x100, 3
    SHARE_ALL = 0x1 | 0x2 | 0x4
    h = k32.CreateFileW(str(path), FILE_WRITE_ATTRIBUTES, SHARE_ALL, None,
                        OPEN_EXISTING, 0, None)
    if h in (None, wintypes.HANDLE(-1).value):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        ft = wintypes.FILETIME()
        if when is None:
            k32.GetSystemTimeAsFileTime(ctypes.byref(ft))
        else:  # Unix seconds -> 100 ns intervals since 1601-01-01
            v = int((when + 11644473600) * 10_000_000)
            ft.dwLowDateTime, ft.dwHighDateTime = v & 0xFFFFFFFF, v >> 32
        if not k32.SetFileTime(h, ctypes.byref(ft), ctypes.byref(ft), ctypes.byref(ft)):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        k32.CloseHandle(h)


def _verify_result(path, h, fixed, signals, annotations, full, signal_only=False):
    check = read_header(path)
    if (check.file_size != h.file_size or check.raw != fixed
            or check.signal_raw != signals):
        raise EDFFormatError("Verification failed. File size or headers differ.")
    if annotations is not None:
        _verify_annotations(check, annotations)
    if full is not None:
        actual = hashlib.sha256()
        with open(path, "rb") as out:
            _stream_body(check, out, digest=actual, signal_only=signal_only)
        if actual.digest() != full.digest():
            raise EDFFormatError("Verification failed. Data records differ.")
    check.revision.check(path)
    return check


def deidentify_file(item: PlanItem, opts: Options) -> FileResult:
    res = FileResult(item.path, warnings=list(item.warnings))
    revision = item.header.revision
    dst = item.destination or output_path_for(item.path, opts)
    written = False
    try:
        with storage.source(item.path, revision, writable=not opts.make_copy) as src:
            h = _read_header(item.path, src)
            if h.revision != revision:
                raise EDFFormatError("Recording changed since validation. Scan again.")
            h.validate_layout(allow_annotation_tail=opts.remove_annotations)
            fixed = new_header_block(h, item.new_start, opts)
            signals = new_signal_header(h)
            res.annotation_channel = bool(h.annotation_signals)
            scrub = res.annotation_channel and opts.remove_annotations
            full = hashlib.sha256() if opts.verify_all else None
            if opts.make_copy:
                cleaner = _Scrub(h) if scrub else None
                with storage.temporary_sibling(dst) as (work, target):
                    storage.write_exact(target, fixed + signals)
                    _stream_body(h, src, dst=target, cleaner=cleaner, digest=full)
                    storage.sync(target)
                    owner = os.fstat(target.fileno())
                    target.close()
                    if cleaner:
                        res.annotations_found = cleaner.count
                    check = _verify_result(work, h, fixed, signals,
                                           cleaner.digest.digest() if cleaner else None, full)
                    if not os.path.samestat(owner, work.lstat()):
                        raise OSError("Temporary file changed before publication")
                    revision.check(item.path, src, header_length=h.header_bytes)
                    check.revision.check(work)
                    storage.publish_copy(work, dst)
            else:
                with tempfile.SpooledTemporaryFile(max_size=CHUNK_BYTES, dir=item.path.parent) as log:
                    patches = _Patches(log)
                    if scrub:
                        res.annotations_found, _ = _annotation_pass(
                            h, True, stream=src, patch_log=patches)
                    if full is not None:
                        _stream_body(h, src, digest=full, signal_only=scrub)
                    for off, digest, data in patches:
                        src.seek(off)
                        if hashlib.sha256(storage.read_exact(src, len(data))).digest() != digest:
                            raise EDFFormatError("Annotations changed during validation")
                    revision.check(item.path, src, header_length=h.header_bytes)
                    src.seek(0)
                    written = True
                    storage.write_exact(src, fixed if signals == h.signal_raw else fixed + signals)
                    for off, _, data in patches:
                        src.seek(off)
                        storage.write_exact(src, data)
                    storage.sync(src)
                    revision.check(item.path, src, after_write=True)
                    _verify_result(dst, h, fixed, signals, patches.digest, full, signal_only=scrub)
                    revision.check(item.path, src, after_write=True)
    except Exception as e:
        raise WriteFailure(str(e), original_changed=written) from e
    res.annotations_removed = res.annotations_found
    res.output = dst
    try:
        stamp_file_times(dst)
    except OSError as e:
        res.warnings.append(f"could not reset file dates: {e}")
    return res


ProgressFn = Callable[[int, int, str], None]


@dataclass
class ScanSummary:
    """Quick header-only look at the selected files (used before running)."""
    files: list[Path] = field(default_factory=list)
    revisions: dict[Path, storage.Revision] = field(default_factory=dict)
    edfplus: int = 0
    plain: int = 0
    annotated: int = 0      # files with an 'EDF Annotations' channel
    bad: list[tuple[Path, str]] = field(default_factory=list)

    @property
    def valid(self) -> int:
        return self.edfplus + self.plain


def scan(files: list[Path], should_stop: Callable[[], bool] | None = None) -> ScanSummary:
    out = ScanSummary(files=list(files))
    for p in files:
        if should_stop and should_stop():
            break
        try:
            h = read_header(p)
            h.validate_layout(allow_annotation_tail=True)
            out.revisions[p] = h.revision
        except (EDFFormatError, OSError) as e:
            out.bad.append((p, str(e)))
            continue
        if h.is_edfplus:
            out.edfplus += 1
        else:
            out.plain += 1
        if h.annotation_signals:
            out.annotated += 1
    return out


def run_batch(folder: str | os.PathLike, opts: Options,
              progress: ProgressFn | None = None,
              files: list[Path] | None = None,
              should_stop: Callable[[], bool] | None = None,
              reviewed: dict[Path, storage.Revision] | None = None) -> BatchResult:
    """De-identify every file. `should_stop` is checked *between* files, so a
    cancel never leaves a file half-written."""
    validate_subject_id(opts.subject_id)
    files = find_edf_files(folder, opts) if files is None else files
    items, abort = plan(files, opts, should_stop=should_stop, reviewed=reviewed)
    result = BatchResult(total=len(files))
    if abort == "Cancelled":
        result.cancelled = True
        return result
    if abort:
        result.aborted = abort
        return result
    total = result.total = len(items)
    for n, item in enumerate(items, 1):
        if should_stop and should_stop():
            result.cancelled = True
            break
        if progress:
            progress(n - 1, total, item.path.name)
        if item.error:
            result.files.append(FileResult(item.path, error=item.error))
            continue
        try:
            result.files.append(deidentify_file(item, opts))
        except WriteFailure as e:   # report and keep going with the other files
            result.files.append(FileResult(item.path, error=str(e),
                                           changed=e.original_changed))
        except Exception as e:      # failed before anything was written
            result.files.append(FileResult(item.path, error=str(e)))
    if progress and not result.cancelled:
        progress(total, total, "")
    return result
