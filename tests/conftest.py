"""Synthetic EDF/EDF+ files built byte-by-byte (no real patient data, ever)."""

from __future__ import annotations

import random
from pathlib import Path

import pytest


def _f(text, width):
    b = str(text).encode("latin-1")
    assert len(b) <= width, (text, width)
    return b.ljust(width, b" ")


def make_edf(path: Path, *, edfplus=False, n_data=2, n_records=6, spr=128,
             record_duration=1, ann_spr=60, annotations=(),
             patient=b"MRN12345 M 01-JAN-1970 Doe_John", recording=None,
             startdate="05.03.19", starttime="22.15.30", n_records_field=None,
             seed=0, reserved=None, signal_reserved="", discontinuous=False) -> Path:
    """Write a small valid EDF (or EDF+C with an annotation channel).

    annotations: iterable of (onset_seconds, text)."""
    rng = random.Random(seed)
    labels = [f"EEG C{i}" for i in range(n_data)]
    sprs = [spr] * n_data
    if edfplus:
        labels.append("EDF Annotations")
        sprs.append(ann_spr)
        if recording is None:
            recording = "Startdate 05-MAR-2019 ADM123 Dr_Smith Nihon_Kohden"
    elif recording is None:
        recording = "Recorded at Hospital X by Tech Y"
    ns = len(labels)
    hdr = b"0       "
    hdr += patient.ljust(80, b" ") if isinstance(patient, bytes) else _f(patient, 80)
    hdr += _f(recording, 80) + _f(startdate, 8) + _f(starttime, 8)
    if reserved is None:
        reserved = ("EDF+D" if discontinuous else "EDF+C") if edfplus else ""
    hdr += _f(256 * (ns + 1), 8) + _f(reserved, 44)
    hdr += _f(n_records if n_records_field is None else n_records_field, 8)
    hdr += _f(record_duration, 8) + _f(ns, 4)
    for lab in labels:
        hdr += _f(lab, 16)
    for lab in labels:
        hdr += _f("AgAgCl electrode" if lab != "EDF Annotations" else "", 80)
    for lab in labels:
        hdr += _f("uV" if lab != "EDF Annotations" else "", 8)
    for lab in labels:
        hdr += _f(-3200 if lab != "EDF Annotations" else -1, 8)
    for lab in labels:
        hdr += _f(3200 if lab != "EDF Annotations" else 1, 8)
    for _ in labels:
        hdr += _f(-32768, 8)
    for _ in labels:
        hdr += _f(32767, 8)
    for _ in labels:
        hdr += _f("HP:0.1Hz LP:75Hz", 80)
    for n in sprs:
        hdr += _f(n, 8)
    for _ in labels:
        hdr += _f(signal_reserved, 32)
    assert len(hdr) == 256 * (ns + 1)

    body = bytearray()
    anns = sorted(annotations)
    for r in range(n_records):
        for _ in range(n_data):
            body += bytes(rng.getrandbits(8) for _ in range(2 * spr))
        if edfplus:
            onset0 = r * record_duration
            tal = f"+{onset0}\x14\x14\x00".encode()
            for onset, text in anns:
                if onset0 <= onset < onset0 + record_duration:
                    tal += f"+{onset}\x14{text}\x14\x00".encode()
            assert len(tal) <= 2 * ann_spr
            body += tal.ljust(2 * ann_spr, b"\x00")
    path.write_bytes(hdr + bytes(body))
    return path


@pytest.fixture
def edf_factory(tmp_path):
    def factory(name="rec.edf", **kw):
        return make_edf(tmp_path / name, **kw)
    return factory
