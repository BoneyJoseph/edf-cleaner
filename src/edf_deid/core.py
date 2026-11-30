"""Core EDF/EDF+ de-identification engine (no GUI code here).

Every header field is handled as raw bytes at a fixed offset, so field lengths
can never shift. Each file is checked completely *before* any byte is written.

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

import os
import shutil
import sys
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Callable, Iterable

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


class EDFFormatError(ValueError):
    """The file is not a valid EDF/EDF+ file, or a check failed."""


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

    @property
    def signal_reserved_offset(self) -> int:
        """File offset of the per-channel 'reserved' fields (32 bytes each), which
        come last in the per-channel header, after label, transducer, physical
        dimension, physical/digital min/max, prefiltering and samples per record."""
        return FIXED_HEADER + self.ns * (16 + 80 + 8 * 5 + 80 + 8)

    @property
    def record_size(self) -> int:
        """Bytes per data record (EDF samples are 2-byte integers)."""
        return 2 * sum(self.samples_per_record)

    @property
    def annotation_signals(self) -> list[int]:
        return [i for i, lab in enumerate(self.labels) if lab in ANNOTATION_LABELS]

    @property
    def complete_records(self) -> int:
        """Data records actually present on disk (handles truncated files and -1)."""
        if self.record_size == 0:
            return 0
        on_disk = (self.file_size - self.header_bytes) // self.record_size
        return on_disk if self.n_records < 0 else min(self.n_records, on_disk)


def _ascii_field(raw: bytes, name: str) -> str:
    try:
        return raw.decode("ascii")
    except UnicodeDecodeError:
        raise EDFFormatError(f"{name} field contains non-ASCII bytes") from None


def _int_field(raw: bytes, name: str) -> int:
    text = _ascii_field(raw, name).strip()
    try:
        return int(text)
    except ValueError:
        raise EDFFormatError(f"{name} field is not an integer: {text!r}") from None


def two_digit_year(yy: int) -> int:
    return 1900 + yy if yy >= 85 else 2000 + yy


def parse_start(raw: bytes, is_edfplus: bool) -> datetime:
    """Start date/time from the header. EDF+ files may carry the 4-digit year
    in the recording field ("Startdate 02-MAR-2002 ..."), which wins."""
    d = raw[STARTDATE].decode("ascii", "replace").strip()
    t = raw[STARTTIME].decode("ascii", "replace").strip()
    try:
        dd, mm, yy = d.split(".")
        hh, mi, ss = t.split(".")
        day, month = int(dd), int(mm)
        hour, minute, second = int(hh), int(mi), int(ss)
    except ValueError:
        raise ValueError(f"unreadable start date/time {d!r} {t!r}") from None

    year = None
    if is_edfplus:
        rec = raw[RECORDING].decode("ascii", "replace").split()
        if len(rec) >= 2 and rec[0] == "Startdate" and rec[1] != "X":
            try:
                rd, rm, ry = rec[1].split("-")
                year = int(ry)
                if (int(rd), MONTHS.index(rm.upper()) + 1) != (day, month):
                    year = None  # inconsistent; fall back to header field
            except ValueError:
                year = None
    if year is None:
        try:
            year = two_digit_year(int(yy))
        except ValueError:
            raise ValueError(f"unreadable start year {yy!r}") from None
    return datetime(year, month, day, hour, minute, second)


def read_header(path: str | os.PathLike) -> EDFHeader:
    """Read and validate an EDF/EDF+ header. Raises EDFFormatError."""
    path = Path(path)
    size = path.stat().st_size
    with open(path, "rb") as f:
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
                     spr, is_plus, start, err, signal_raw=sig)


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
            if age <= MAX_EXACT_AGE:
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
    for tal in block.split(b"\x00"):
        if not tal:
            continue
        parts = tal.split(b"\x14")
        n += sum(1 for p in parts[1:] if p.strip())
    return n


def _scrub_annotation_block(block: bytes, keep_timekeeping: bool,
                            strict: bool = True) -> bytes:
    """Remove every annotation text, keeping only the timekeeping TAL
    ("+onset\\x14\\x14\\x00") that EDF+ requires at the start of each record.

    strict=False (annotation channel in a file without the EDF+ marker, or a
    record cut short at the end of a truncated file): if there is no usable
    time stamp, the whole block is blanked instead of refusing the file."""
    if not keep_timekeeping:
        return bytes(len(block))
    end = block.find(b"\x00")
    first = block[:end if end >= 0 else len(block)]
    onset = first.split(b"\x14", 1)[0]
    new = onset + b"\x14\x14\x00"
    if onset[:1] not in (b"+", b"-") or end < 0:
        if strict:
            raise EDFFormatError("EDF+ annotation record lacks a timekeeping stamp")
        return bytes(len(block))
    if len(new) > len(block):
        if strict:
            raise EDFFormatError("annotation signal too short for timekeeping stamp")
        return bytes(len(block))
    return new.ljust(len(block), b"\x00")


def _annotation_spans(h: EDFHeader) -> Iterable[tuple[int, int, bool, bool]]:
    """(file offset, length, is_first_annotation_signal, cut_short) for every
    record, including a final record cut short in a truncated file (only the
    bytes that exist on disk)."""
    offsets, pos = [], 0
    for n in h.samples_per_record:
        offsets.append(pos)
        pos += 2 * n
    ann = h.annotation_signals
    if not ann or h.record_size == 0:
        return
    records = h.complete_records
    partial = ((h.file_size - h.header_bytes) % h.record_size != 0
               and (h.n_records < 0 or records < h.n_records))
    for r in range(records + (1 if partial else 0)):
        base = h.header_bytes + r * h.record_size
        for k, s in enumerate(ann):
            start, full = base + offsets[s], 2 * h.samples_per_record[s]
            length = min(full, h.file_size - start)
            if length <= 0:
                continue
            yield start, length, k == 0, length < full


#: annotation blocks are read in large sequential chunks, not one request per
#: record (each request is a round trip on a network drive)
CHUNK_BYTES = 8 * 1024 * 1024


def _annotation_pass(h: EDFHeader, scrub: bool) -> tuple[int, list[tuple[int, bytes]]]:
    """Read every annotation block once. Returns (number of annotation texts,
    patches) where patches are the (offset, new bytes) needed to remove all
    annotation text (only when scrub=True, and only for blocks that change).
    Raises before anything is written if an EDF+ record is malformed."""
    count, patches = 0, []
    group: list[tuple[int, int, bool, bool]] = []

    def flush(f) -> None:
        nonlocal count
        if not group:
            return
        start = group[0][0]
        f.seek(start)
        buf = f.read(group[-1][0] + group[-1][1] - start)
        for off, length, first, cut in group:
            old = buf[off - start: off - start + length]
            count += _count_tal_texts(old)
            if scrub:
                new = _scrub_annotation_block(old, keep_timekeeping=first,
                                              strict=h.is_edfplus and not cut)
                if new != old:
                    patches.append((off, new))
        group.clear()

    with open(h.path, "rb") as f:
        for span in _annotation_spans(h):
            if group and span[0] + span[1] - group[0][0] > CHUNK_BYTES:
                flush(f)
            group.append(span)
        flush(f)
    return count, patches


def count_annotations(h: EDFHeader) -> int:
    """Number of annotation texts (reads every record: only used when needed)."""
    return _annotation_pass(h, scrub=False)[0] if h.annotation_signals else 0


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


@dataclass
class PlanItem:
    path: Path
    header: EDFHeader | None = None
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
        if not p.is_file() or p.suffix.lower() not in EDF_EXTENSIONS:
            continue
        if opts.make_copy and p.stem.endswith(opts.copy_suffix):
            continue  # don't de-identify our own earlier copies again
        files.append(p)
    return sorted(files)


def plan(files: list[Path], opts: Options) -> tuple[list[PlanItem], str | None]:
    """Validate every file and compute its new start date/time.

    Returns (items, abort_reason). In "shift" mode the batch is aborted if any
    file's original date can't be read, because the offset would be wrong.
    """
    check_year(opts.target_date)
    items = []
    for p in files:
        item = PlanItem(p)
        try:
            item.header = read_header(p)
        except (EDFFormatError, OSError) as e:
            item.error = str(e)
        items.append(item)

    good = [i for i in items if i.error is None]
    if opts.date_mode == "shift":
        unreadable = [i for i in good if i.header.start is None]
        if unreadable:
            names = ", ".join(i.path.name for i in unreadable[:5])
            return items, ("Shift mode needs every file's original date, but "
                           f"these are unreadable: {names}")
        if good:
            earliest = min(i.header.start for i in good)
            offset = timedelta(days=(opts.target_date - earliest.date()).days)
            for i in good:
                i.new_start = i.header.start + offset
    elif opts.date_mode == "fixed":
        for i in good:
            t = i.header.start.time() if i.header.start else datetime.min.time()
            i.new_start = datetime.combine(opts.target_date, t)
    else:
        raise ValueError(f"unknown date mode {opts.date_mode!r}")

    for i in good:
        if opts.clear_time:
            i.new_start = i.new_start.replace(hour=0, minute=0, second=0)
        try:
            check_year(i.new_start)
        except ValueError as e:
            i.error = str(e)
    return items, None


def new_header_block(h: EDFHeader, new_start: datetime, opts: Options) -> bytes:
    sid = validate_subject_id(opts.subject_id)
    block = bytearray(h.raw)
    sex, birth = research_subfields(h, new_start, opts.keep_sex, opts.keep_age)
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


def deidentify_file(item: PlanItem, opts: Options) -> FileResult:
    h, res = item.header, FileResult(item.path)
    # Everything that can fail on bad input happens before the first write.
    # Annotation channels are handled wherever they occur, even in files that
    # lack the 'EDF+C' marker (some exporters forget it).
    block = new_header_block(h, item.new_start, opts)
    sig_block = new_signal_header(h)
    # Keeping annotations (the default) needs no pass over the data at all: only
    # the header is written, like the original app. Removing them has to touch
    # every record, in one sequential pass.
    res.annotation_channel = bool(h.annotation_signals)
    patches: list[tuple[int, bytes]] = []
    if opts.remove_annotations and h.annotation_signals:
        res.annotations_found, patches = _annotation_pass(h, scrub=True)

    dst = output_path_for(item.path, opts)
    work = dst.with_name(dst.name + ".part") if opts.make_copy else dst
    written = replaced = False
    try:
        if opts.make_copy:
            shutil.copyfile(item.path, work)   # copyfile: don't carry timestamps over
        with open(work, "r+b") as f:
            written = True
            f.seek(0)   # whole header in one write (one request on a network drive)
            f.write(block + sig_block if sig_block != h.signal_raw else block)
            for off, data in patches:
                f.seek(off)
                f.write(data)
            f.flush()
            os.fsync(f.fileno())
        if work != dst:
            os.replace(work, dst)
            replaced = True
        # read back and confirm the file now says exactly what we intended
        check = read_header(dst)
        if check.raw != block or check.signal_raw != sig_block:
            raise EDFFormatError("verification failed: header differs after writing")
        if check.labels != h.labels or check.samples_per_record != h.samples_per_record:
            raise EDFFormatError("verification failed: channel definitions changed")
    except BaseException as e:
        if opts.make_copy:   # never leave an unfinished or unverified copy behind
            for leftover in ([work] + ([dst] if replaced else [])):
                try:
                    if leftover != item.path and leftover.exists():
                        leftover.unlink()
                except OSError:
                    pass
        if not isinstance(e, Exception):
            raise
        raise WriteFailure(str(e), original_changed=written and not opts.make_copy) from e
    if opts.remove_annotations:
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
              should_stop: Callable[[], bool] | None = None) -> BatchResult:
    """De-identify every file. `should_stop` is checked *between* files, so a
    cancel never leaves a file half-written."""
    validate_subject_id(opts.subject_id)
    files = find_edf_files(folder, opts) if files is None else files
    items, abort = plan(files, opts)
    result = BatchResult()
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
