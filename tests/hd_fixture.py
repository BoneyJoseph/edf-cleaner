"""Deterministic, dependency-free synthetic EEG for stress and packaged-app tests."""

from decimal import Decimal
from pathlib import Path


def generate(path: Path, channels, rate, records, duration="1", *, stride=60, sparse=False):
    seconds = Decimal(duration)
    samples = int(seconds * rate)
    if samples <= 0 or samples != seconds * rate:
        raise ValueError("Each channel must have an integral number of samples per record.")

    def pad(value, length):
        raw = str(value).encode("ascii")
        if len(raw) > length:
            raise ValueError("Header field exceeds its width")
        return raw.ljust(length, b" ")

    ns = channels + 1
    header = (b"0       " + pad("TEST M 01-JAN-1970 SYNTHETIC", 80)
              + pad("Startdate 05-MAR-2019 X X X", 80) + b"05.03.1912.34.56"
              + pad(256 * (ns + 1), 8) + pad("EDF+C", 44) + pad(records, 8)
              + pad(duration, 8) + pad(ns, 4))
    header += b"".join(pad(f"EEG C{i}", 16) for i in range(channels)) + pad("EDF Annotations", 16)
    for width, data, ann in [(80, "AgAgCl", ""), (8, "uV", ""), (8, -3200, -1),
                             (8, 3200, 1), (8, -32768, -32768), (8, 32767, 32767),
                             (80, "", ""), (8, samples, 60), (32, "", "")]:
        header += pad(data, width) * channels + pad(ann, width)
    if len(header) != 256 * (ns + 1):
        raise ValueError("Invalid generated header")
    size = samples * channels * 2
    if not sparse:
        waveform = b"".join(i.to_bytes(2, "little") * samples for i in range(channels))
    with path.open("wb") as f:
        f.write(header)
        for r in range(records):
            stamp = f"+{seconds * r:f}".encode()
            note = stamp + b"\x14\x14\x00"
            if r % stride == 0:
                note += stamp + b"\x14SYNTHETIC EVENT\x14\x00"
            if sparse:
                f.seek(size - 8, 1)
            else:
                f.write(memoryview(waveform)[:-8])
            f.write(r.to_bytes(8, "little"))
            f.write(note.ljust(120, b"\0"))
    return len(header), size
