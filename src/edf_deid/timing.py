"""Shared EDF+ timekeeping and TAL syntax checks."""

from __future__ import annotations

import re
from decimal import Context, Decimal, InvalidOperation


class EDFFormatError(ValueError):
    """The file is not a valid EDF/EDF+ file, or a check failed."""


_NUMBER = re.compile(rb"(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)")
_DURATION = re.compile(rb"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[Ee][+-]?[0-9]+)?")
# Bound work on untrusted fields and retain enough precision for arithmetic
# with the entire timestamp, header duration, and eight-digit record index.
MAX_NUMBER_BYTES = 64
EXACT = Context(prec=2 * MAX_NUMBER_BYTES + 4)


def valid_number(raw: bytes, signed: bool) -> bool:
    if signed:
        if raw[:1] not in (b"+", b"-"):
            return False
        raw = raw[1:]
    if len(raw) > MAX_NUMBER_BYTES:
        # A common fast-path probe passes a whole multi-event block here.
        # Only reject an oversized number, not an unrelated sequence of TALs.
        if _NUMBER.fullmatch(raw):
            raise EDFFormatError("Annotation time exceeds the supported precision")
        return False
    return _NUMBER.fullmatch(raw) is not None


def timekeeper(raw: bytes) -> bytes:
    """Return only a signed numeric onset followed by an empty first entry."""
    end = raw.find(b"\x00")
    sep = raw.find(b"\x14")
    if (sep <= 0 or end < sep + 2 or raw[sep:sep+2] != b"\x14\x14"
            or raw[end-1] != 20 or b"\x15" in raw[sep:end]
            or not valid_number(raw[:sep], True)):
        raise EDFFormatError("EDF+ annotation record lacks a valid timekeeping stamp")
    return raw[:sep]


def duration_of(raw: bytes, *, event_only=False) -> Decimal:
    raw = raw.strip(b" ")
    if not _DURATION.fullmatch(raw):
        raise EDFFormatError("Record duration is not a number")
    try:
        value = Decimal(raw.decode("ascii"))
    except (InvalidOperation, UnicodeDecodeError):
        raise EDFFormatError("Record duration is not a number") from None
    if (not value.is_finite() or value < 0 or (not value and not event_only)
            or abs(value.adjusted()) > 12):
        raise EDFFormatError("Invalid record duration")
    return value


class Timeline:
    """Validate continuous offsets, including fractional starts, and real gaps."""

    def __init__(self, duration, interrupted):
        self.duration = duration
        self.interrupted = interrupted
        self.phase = None
        self.previous = None

    def add(self, record, start):
        if self.interrupted:
            if ((record == 0 and not 0 <= start < 1)
                    or (self.previous is not None and start < EXACT.add(self.previous, self.duration))):
                raise EDFFormatError("Invalid or overlapping interrupted record timing")
        else:
            phase = EXACT.subtract(start, EXACT.multiply(self.duration, record))
            if not 0 <= phase < 1 or (self.phase is not None and self.phase != phase):
                raise EDFFormatError("Inconsistent continuous record times. Repair is ambiguous.")
            self.phase = phase
        self.previous = start
