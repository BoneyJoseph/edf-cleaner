"""Synthetic EDF/EDF+ files built byte-by-byte (no real patient data, ever)."""

from __future__ import annotations

import random
from pathlib import Path

import pytest


@pytest.fixture(scope="session")
def root():
    """One Tk interpreter for the whole test process, as in the desktop app."""
    import os
    import sys

    tk = pytest.importorskip("tkinter")
    try:
        window = tk.Tk()
    except tk.TclError as exc:
        if sys.platform == "win32" or os.environ.get("GITHUB_ACTIONS"):
            raise
        pytest.skip(f"no display ({exc})")
    yield window
    window.destroy()


@pytest.fixture(autouse=True)
def isolated_desktop_settings(request):
    """Never read or write the user’s real preferences in desktop tests."""
    if "root" in request.fixturenames:
        from edf_deid import preferences
        path = request.getfixturevalue("tmp_path") / "preferences.json"
        request.getfixturevalue("monkeypatch").setattr(preferences, "settings_path", lambda: path)


@pytest.fixture
def app(root, monkeypatch):
    from tkinter import Toplevel, messagebox
    from edf_deid import gui

    # Avoid native prompts and launching Explorer. Individual tests can override.
    monkeypatch.setattr(messagebox, "askyesno", lambda *a, **k: True)
    monkeypatch.setattr(messagebox, "askyesnocancel", lambda *a, **k: False)
    monkeypatch.setattr(gui, "_open_in_explorer", lambda *a: None)
    for name in ("showinfo", "showwarning", "showerror"):
        monkeypatch.setattr(messagebox, name, lambda *a, **k: "ok")
    yield gui.App(root)
    # Include any replacement App frame created by a restart test.
    for child in root.winfo_children():
        if isinstance(child, (Toplevel, gui.App)):
            child.destroy()
    root.update()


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
