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

import gzip
import hashlib
import io
import os
import re
import shutil
import stat
import struct
import sys
from dataclasses import dataclass, field, replace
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
# These limits apply only to auxiliary data, never to EEG sample counts.
MAX_SIGNALS = 4096
MAX_ANNOTATION_BYTES = 8 * 1024 * 1024
MAX_RECOVERY_BYTES = 64 * 1024 * 1024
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
        if any(self.samples_per_record[i] * 2 > MAX_ANNOTATION_BYTES
               for i in self.annotation_signals):
            raise EDFFormatError("An annotation channel exceeds 8 MiB in a single record")
        duration_of(self.raw[RECORD_DURATION], event_only=len(self.annotation_signals) == self.ns)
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
        channels = set(self.annotation_signals)
        for i, n in enumerate(self.samples_per_record):
            if i in channels:
                spans.append((start, n * 2))
            start += n * 2
        return tuple(spans)


def _ascii_field(raw: bytes, name: str) -> str:
    try:
        return raw.decode("ascii")
    except UnicodeDecodeError:
        raise EDFFormatError(f"{name} field contains non-ASCII bytes") from None


def _int_field(raw: bytes, name: str) -> int:
    text = _ascii_field(raw, name).strip(" ")
    if not re.fullmatch(r"[+-]?[0-9]+", text):
        raise EDFFormatError(f"{name} field is not an integer: {text!r}")
    return int(text)


def two_digit_year(yy: int) -> int:
    return 1900 + yy if yy >= 85 else 2000 + yy


def _clock(raw):
    text = raw[STARTTIME].decode("ascii", "replace").strip()
    try:
        if not re.fullmatch(r"[0-9]{2}\.[0-9]{2}\.[0-9]{2}", text):
            raise ValueError
        hh, mm, ss = map(int, text.split("."))
        return datetime(2000, 1, 1, hh, mm, ss).time()
    except ValueError:
        raise ValueError("unreadable start time") from None


def _date(raw, is_edfplus):
    try:
        if not re.fullmatch(rb"[0-9]{2}\.[0-9]{2}\.[0-9]{2}", raw[STARTDATE]):
            raise ValueError
        day, month, yy = map(int, raw[STARTDATE].split(b"."))
        year = two_digit_year(yy)
        if is_edfplus:
            rec = raw[RECORDING].decode("ascii", "replace").split()
            if len(rec) >= 2 and rec[0] == "Startdate":
                recorded = _parse_edfplus_date(rec[1])
                if recorded:
                    if (recorded.day, recorded.month, recorded.year % 100) != (day, month, yy):
                        raise ValueError
                    year = recorded.year
        return date(year, month, day)
    except ValueError:
        raise ValueError("unreadable start date") from None


def parse_start(raw: bytes, is_edfplus: bool) -> datetime:
    return datetime.combine(_date(raw, is_edfplus), _clock(raw))


def read_header(path: str | os.PathLike) -> EDFHeader:
    """Read and validate an EDF/EDF+ header. Raises EDFFormatError."""
    path = Path(path)
    with storage.open_regular(path) as f:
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
    if ns < 1 or ns > MAX_SIGNALS:
        raise EDFFormatError(f"Expected 1 to {MAX_SIGNALS} signals, got {ns}")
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
    labels = [_ascii_field(sig[16 * i:16 * (i + 1)], "signal label").strip(" ")
              for i in range(ns)]
    for label in labels:
        # An unrecognised variant beside a valid timing channel must not be
        # mistaken for EEG and silently retained by "remove all".
        canonical = re.sub(r"[^a-z]", "", label.lower())
        if label not in ANNOTATION_LABELS and canonical.startswith(("edfannotation", "bdfannotation")):
            raise EDFFormatError("Ambiguous annotation channel label. Check the source export.")
        if not label.isprintable():
            raise EDFFormatError("Signal label contains control characters")
    spr_off = ns * (16 + 80 + 8 + 8 + 8 + 8 + 8 + 80)
    spr = [_int_field(sig[spr_off + 8 * i: spr_off + 8 * (i + 1)],
                      "samples per record") for i in range(ns)]
    if any(n < 0 for n in spr):
        raise EDFFormatError("negative samples-per-record value")

    reserved = raw[RESERVED].decode("ascii", "replace")
    is_plus = reserved.startswith(("EDF+C", "EDF+D"))
    if not is_plus and reserved.lstrip().upper().startswith(("EDF+", "BDF+")):
        raise EDFFormatError("Unrecognized EDF+ marker. Check the source export.")

    try:
        start, err = parse_start(raw, is_plus), None
    except ValueError as e:
        start, err = None, str(e)

    return EDFHeader(path, size, raw, ns, header_bytes, n_records, labels,
                     spr, is_plus, start, err, signal_raw=sig, revision=revision)


# --- new field values -------------------------------------------------------

def validate_subject_id(subject_id: str) -> str:
    """Return the cleaned subject ID or raise ValueError with a readable message."""
    sid = subject_id.strip(" ")
    if not (sid.isascii() and sid.isprintable()):
        raise ValueError("Subject ID may only contain printable ASCII characters")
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
    if not re.fullmatch(r"[0-9]{2}-[A-Za-z]{3}-[0-9]{4}", text):
        return None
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
    if keep_age and len(parts) > 2:
        try:
            # A damaged clock need not discard an independently valid date.
            day = _date(h.raw, h.is_edfplus)
        except ValueError:
            return sex, birth
        bd = _parse_edfplus_date(parts[2])
        if bd is not None and bd <= day:
            age = age_on(bd, day)
            if age <= MAX_EXACT_AGE and new_start.date() != day:
                try:
                    shifted = bd + (new_start.date() - day)
                    # A leap-day difference can cross a birthday. Never emit
                    # an apparent age of 90+ under the research option.
                    if age_on(shifted, new_start.date()) <= MAX_EXACT_AGE:
                        birth = edfplus_date(shifted)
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

_TAL_TEXT = re.compile(rb"\x14([^\x14\x00]+)")


def _count_tal_texts(block: bytes) -> int:
    # Delimiter-dense corrupt blocks must not allocate millions of list entries.
    return sum(1 for value in _TAL_TEXT.finditer(block) if value[1].strip())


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


def _annotation_pass(h: EDFHeader, scrub: bool, *, stream=None, patch_log=None, should_stop=None):
    """Public diagnostic form returns patches. Production streams into a bounded log."""
    h.validate_layout(allow_annotation_tail=True)
    if stream is None:
        with storage.source(h.path, h.revision) as f:
            h.revision.check(h.path, f, header_length=h.header_bytes)
            result = _annotation_pass(h, scrub, stream=f, patch_log=patch_log, should_stop=should_stop)
            h.revision.check(h.path, f)
            return result
    cleaner = _Scrub(h) if scrub and h.annotation_signals else None
    count, patches = 0, []
    for off, first, old in annotation_blocks(h, stream):
        _checkpoint(should_stop)
        if cleaner is None:
            count += _count_tal_texts(old)
            continue
        new = cleaner.process(off, first, old)
        if patch_log is not None:
            patch_log.original_annotations.update(old)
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
    """Bounded, compressed rollback journal. Never spill original PHI to disk.

    Only ranges that will be written are recorded. Keep both versions so an
    incomplete write can be undone while we still hold the original handle.
    """
    prefix = struct.Struct("<QI")
    digest = None

    def __init__(self):
        self.original_annotations = hashlib.sha256()
        self.stream = io.BytesIO()
        self.writer = gzip.GzipFile(fileobj=self.stream, mode="wb", compresslevel=1)

    def _check_size(self):
        if self.stream.tell() > MAX_RECOVERY_BYTES:
            raise EDFFormatError("Too much data for safe in-place recovery. Create a copy instead.")

    def append(self, offset, old, new):
        if len(new) != len(old):
            raise EDFFormatError("In-place changes must preserve field lengths")
        self.writer.write(self.prefix.pack(offset, len(new)))
        self.writer.write(old)
        self.writer.write(new)
        self._check_size()

    def finish(self):
        self.writer.close()
        self._check_size()

    def __iter__(self):
        self.stream.seek(0)
        with gzip.GzipFile(fileobj=self.stream, mode="rb") as records:
            while info := records.read(self.prefix.size):
                offset, size = self.prefix.unpack(info)
                yield offset, storage.read_exact(records, size), storage.read_exact(records, size)

    def restore(self, f, attempted):
        for i, (off, old, _) in enumerate(self):
            if i >= attempted:
                break
            f.seek(off)
            storage.write_exact(f, old)
        storage.sync(f)
        for i, (off, old, _) in enumerate(self):
            if i >= attempted:
                break
            f.seek(off)
            if storage.read_exact(f, len(old)) != old:
                raise OSError("Restored bytes differ from the original")


def _verify_annotations(h, expected, should_stop=None):
    # Hash *all* physical annotation ranges, including originally empty ones.
    actual = hashlib.sha256()
    with storage.open_regular(h.path) as f:
        for _, _, data in annotation_blocks(h, f):
            _checkpoint(should_stop)
            actual.update(data)
    if actual.digest() != expected:
        raise EDFFormatError("Annotation verification failed. Do not share this file.")


def _stream_body(h, src, *, dst=None, cleaner=None, digest=None, signal_only=False,
                 should_stop=None, annotation_digest=None):
    """Copy and/or hash in bounded chunks, inserting only sanitized annotation data."""
    src.seek(h.header_bytes)
    pos = h.header_bytes

    def transfer(end):
        nonlocal pos
        while pos < end:
            _checkpoint(should_stop)
            chunk = storage.read_exact(src, min(CHUNK_BYTES, end - pos))
            if digest is not None:
                digest.update(chunk)
            if dst is not None:
                storage.write_exact(dst, chunk)
            pos += len(chunk)

    if cleaner or signal_only:
        for off, size, first, _ in _annotation_spans(h):
            transfer(off)
            _checkpoint(should_stop)
            old = storage.read_exact(src, size)
            pos += size
            if annotation_digest is not None:
                annotation_digest.update(old)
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
    should_stop: Callable[[], bool] | None = field(default=None, repr=False, compare=False)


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


class _Cancelled(InterruptedError):
    pass


def _checkpoint(should_stop):
    if should_stop and should_stop():
        raise _Cancelled("Cancelled")


def _junction(entry):
    status = entry.stat(follow_symlinks=False)
    return getattr(status, "st_reparse_tag", 0) == stat.IO_REPARSE_TAG_MOUNT_POINT


def find_edf_files(folder: str | os.PathLike, opts: Options, *, should_stop=None) -> list[Path]:
    """Scan without following child directory links or hiding directory errors."""
    directories, files = [Path(folder)], []
    suffix = opts.copy_suffix.casefold() if opts.make_copy else ""
    while directories:
        _checkpoint(should_stop)
        directory = directories.pop()
        with os.scandir(directory) as entries:
            for entry in entries:
                _checkpoint(should_stop)
                if opts.recursive and entry.is_dir(follow_symlinks=False):
                    # On Windows junctions are directories, even with nofollow.
                    if os.name != "nt" or not _junction(entry):
                        directories.append(Path(entry.path))
                    continue
                p = Path(entry.path)
                if p.suffix.lower() not in EDF_EXTENSIONS or entry.is_dir(follow_symlinks=False):
                    continue
                if suffix and p.stem.casefold().endswith(suffix):
                    continue
                # Include broken links and special files so scan can report
                # the rejection instead of silently omitting an input.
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
    if opts.make_copy and (not opts.copy_suffix.strip() or not opts.copy_suffix.isprintable()
                           or any(c in opts.copy_suffix for c in '/\\:<>"|?*')):
        raise ValueError("Invalid copy suffix")
    items, inputs, destinations, dates = [], set(), set(), {}
    # One capacity query per volume, even for thousands of files on a share.
    volumes = {}
    parents = {}
    for n, p in enumerate(files, 1):
        if should_stop and should_stop():
            return items, "Cancelled"
        p = Path(p)
        item = PlanItem(p, should_stop=should_stop)
        items.append(item)
        if opts.make_copy:
            dst = (p.with_name(f"recording_{n:06d}{opts.copy_suffix}.edf")
                   if opts.neutral_names else output_path_for(p, opts))
            item.destination = dst
            # Resolve only the parent: following an existing destination can
            # otherwise lose the collision or fail on a dangling symlink loop.
            if dst.parent not in parents:
                try:
                    parents[dst.parent] = dst.parent.resolve()
                except (OSError, RuntimeError) as exc:
                    return items, f"Cannot resolve output folder for {p.name} ({exc})"
            key = str(parents[dst.parent] / dst.name).casefold()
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
            if not opts.make_copy:
                storage.check_regular(p.lstat(), writable=True)
            identity = (h.revision.device, h.revision.inode) if h.revision.inode else p.resolve()
            if identity in inputs:
                return items, f"Duplicate input or file alias: {p.name}"
            inputs.add(identity)
            item.header = HeaderSummary(h.raw, h.is_edfplus, h.start, h.revision)
            if opts.make_copy:
                volume = (h.revision.device, parents[p.parent].anchor.casefold())
                sample, needed = volumes.get(volume, (p.parent, 0))
                volumes[volume] = sample, needed + h.file_size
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
    for folder, needed in volumes.values():
        if should_stop and should_stop():
            return items, "Cancelled"
        try:
            free = shutil.disk_usage(folder).free
        except OSError:
            # Some shares do not report free space. A failed staged write
            # still never publishes a partial output.
            continue
        if free < needed:
            return items, (f"Insufficient space for copies on the volume containing {folder}. "
                           f"Need {needed:,} bytes, {free:,} available.")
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
    if len(block) != FIXED_HEADER:
        raise EDFFormatError("Fixed header length changed")
    return bytes(block)


def new_signal_header(h: EDFHeader) -> bytes:
    """Per-channel header with only the 32-byte 'reserved' fields blanked.
    Channel labels, transducer, units, ranges, filters and samples per record
    are copied byte for byte."""
    keep = h.signal_reserved_offset - FIXED_HEADER
    out = h.signal_raw[:keep] + b" " * (32 * h.ns)
    if len(out) != len(h.signal_raw):
        raise EDFFormatError("Signal header length changed")
    return out


def _annotation_patches(h: EDFHeader) -> list[tuple[int, bytes]]:
    return _annotation_pass(h, scrub=True)[1] if h.annotation_signals else []


def stamp_file_times(path: Path, when: float | None = None, *, stream=None) -> None:
    """Reset timestamps on an open handle. Never follow a replaced output path."""
    if stream is None:
        with storage.open_regular(path, writable=True) as f:
            stamp_file_times(path, when, stream=f)
        return
    if sys.platform != "win32":
        os.utime(stream.fileno(), None if when is None else (when, when))
        return

    import ctypes
    import msvcrt
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    pft = ctypes.POINTER(wintypes.FILETIME)
    k32.SetFileTime.argtypes = [wintypes.HANDLE, pft, pft, pft]
    k32.SetFileTime.restype = wintypes.BOOL
    handle = msvcrt.get_osfhandle(stream.fileno())
    ft = wintypes.FILETIME()
    if when is None:
        k32.GetSystemTimeAsFileTime(ctypes.byref(ft))
    else:
        v = int((when + 11644473600) * 10_000_000)
        ft.dwLowDateTime, ft.dwHighDateTime = v & 0xFFFFFFFF, v >> 32
    if not k32.SetFileTime(handle, ctypes.byref(ft), ctypes.byref(ft), ctypes.byref(ft)):
        raise ctypes.WinError(ctypes.get_last_error())


def _stamp_or_warn(path, stream, result):
    try:
        stamp_file_times(path, stream=stream)
    except (OSError, ValueError, TypeError, NotImplementedError) as e:
        result.warnings.append(f"could not reset file dates: {e}")


def _verify_result(path, h, fixed, signals, annotations, full, signal_only=False, should_stop=None):
    check = read_header(path)
    if (check.file_size != h.file_size or check.raw != fixed
            or check.signal_raw != signals):
        raise EDFFormatError("Verification failed. File size or headers differ.")
    if full is not None:
        # A full copy digest includes sanitized annotation bytes already.
        # For in-place removal hash both domains in one sequential pass.
        actual = hashlib.sha256()
        ann_hash = hashlib.sha256() if signal_only else None
        with storage.open_regular(path) as out:
            _stream_body(check, out, digest=actual, signal_only=signal_only,
                         annotation_digest=ann_hash, should_stop=should_stop)
        if actual.digest() != full.digest():
            raise EDFFormatError("Verification failed. Data records differ.")
        if ann_hash is not None and ann_hash.digest() != annotations:
            raise EDFFormatError("Annotation verification failed. Do not share this file.")
    elif annotations is not None:
        _verify_annotations(check, annotations, should_stop)
    check.revision.check(path)
    return check


def _overwrite(src, h, fixed, signals, scrub, full, result, should_stop):
    patches = _Patches()
    if signals == h.signal_raw:
        patches.append(0, h.raw, fixed)
    else:
        patches.append(0, h.raw + h.signal_raw, fixed + signals)
    if scrub:
        result.annotations_found, _ = _annotation_pass(
            h, True, stream=src, patch_log=patches, should_stop=should_stop)
    patches.finish()
    if full is not None:
        _stream_body(h, src, digest=full, signal_only=scrub, should_stop=should_stop)
    for off, original, _ in patches:
        if off:
            _checkpoint(should_stop)
            src.seek(off)
            if storage.read_exact(src, len(original)) != original:
                raise EDFFormatError("Annotations changed during validation")
    h.revision.check(h.path, src, header_length=h.header_bytes)
    if scrub or full is not None:
        _checkpoint(should_stop)

    _checkpoint(should_stop)
    attempted = 0
    try:
        for off, _, data in patches:
            src.seek(off)
            attempted += 1  # include a short write, even if it raises
            storage.write_exact(src, data)
        storage.sync(src)
        h.revision.check(h.path, src, after_write=True)
        _verify_result(h.path, h, fixed, signals, patches.digest, full, signal_only=scrub)
        h.revision.check(h.path, src, after_write=True)
    except BaseException as error:
        try:
            h.revision.check(h.path, src, after_write=True)
            patches.restore(src, attempted)
            # Corruption can be outside the edited ranges. Do not report a
            # clean recovery unless the original verification scope agrees.
            h.revision.check(h.path, src, after_write=True, header_length=h.header_bytes)
            if full is not None:
                restored = hashlib.sha256()
                _stream_body(h, src, digest=restored, signal_only=scrub)
                if restored.digest() != full.digest():
                    raise EDFFormatError("Original sample verification failed")
            if scrub:
                _verify_annotations(h, patches.original_annotations.digest())
            h.revision.check(h.path, src, after_write=True)
        except BaseException as recovery:
            raise WriteFailure(f"{error}. Recovery failed: {recovery}. Check the backup.", True) from error
        if not isinstance(error, Exception):
            raise
        raise WriteFailure(f"{error}. Restored the original edited ranges.", False) from error
    _stamp_or_warn(h.path, src, result)


def deidentify_file(item: PlanItem, opts: Options) -> FileResult:
    res = FileResult(item.path, warnings=list(item.warnings))
    if item.error or item.header is None or item.new_start is None:
        raise WriteFailure("A validated file plan is required", False)
    if opts.make_copy != (item.destination is not None):
        raise WriteFailure("Output mode changed since planning. Scan again.", False)
    revision = item.header.revision
    dst = item.destination or item.path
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
                    _stream_body(h, src, dst=target, cleaner=cleaner, digest=full,
                                 should_stop=item.should_stop)
                    storage.sync(target)
                    _stamp_or_warn(work, target, res)
                    owner = os.fstat(target.fileno())
                    target.close()
                    if cleaner:
                        res.annotations_found = cleaner.count
                    check = _verify_result(work, h, fixed, signals,
                                           cleaner.digest.digest() if cleaner else None, full,
                                           should_stop=item.should_stop)
                    if not os.path.samestat(owner, storage.named_stat(work)):
                        raise OSError("Temporary file changed before publication")
                    revision.check(item.path, src, header_length=h.header_bytes)
                    check.revision.check(work)
                    _checkpoint(item.should_stop)
                    storage.publish_copy(work, dst)
                    if not os.path.samestat(owner, storage.named_stat(dst)):
                        raise OSError("Published copy changed. Check the output folder.")
            else:
                _overwrite(src, h, fixed, signals, scrub, full, res, item.should_stop)
                written = True
    except (_Cancelled, WriteFailure):
        raise
    except Exception as e:
        raise WriteFailure(str(e), original_changed=written) from e
    res.annotations_removed = res.annotations_found
    res.output = dst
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
    out = ScanSummary(files=[Path(p) for p in files])
    for p in out.files:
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
    """Cancel safely during discovery, preflight or copying. Finish any
    in-place write and verification once modifications start."""
    # Keep callbacks and the caller from modifying options on a running batch.
    opts = replace(opts)
    validate_subject_id(opts.subject_id)
    if files is None:
        try:
            files = find_edf_files(folder, opts, should_stop=should_stop)
        except _Cancelled:
            return BatchResult(cancelled=True)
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
        except _Cancelled:
            result.cancelled = True
            break
        except WriteFailure as e:
            result.files.append(FileResult(item.path, error=str(e),
                                           changed=e.original_changed))
        except Exception as e:      # failed before anything was written
            result.files.append(FileResult(item.path, error=str(e)))
    if progress and not result.cancelled:
        progress(total, total, "")
    return result
