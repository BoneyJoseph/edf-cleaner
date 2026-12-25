"""Persistence boundaries, including a real exit and relaunch on GUI runners."""

import json
import os
import subprocess
import sys
from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest

from edf_deid import APP_NAME, preferences, storage
from edf_deid.preferences import Preferences


@pytest.fixture
def profile(tmp_path, monkeypatch):
    path = tmp_path / "profile" / "preferences.json"
    monkeypatch.setattr(preferences, "settings_path", lambda: path)
    return path


def test_fresh_profile_and_round_trip(profile):
    assert preferences.load() == Preferences(make_copy=False, neutral_names=True)
    assert not profile.exists()
    settings = Preferences(make_copy=True, clear_time=True, shift=True,
                           verify_all=True, target_date=date(2024, 2, 29))
    preferences.save(settings)
    assert preferences.load() == settings
    assert set(json.loads(profile.read_bytes())) == {
        "version", "target_date", "keep_age", "keep_sex", "shift", "clear_time",
        "verify_all", "remove_annotations", "recursive", "make_copy", "neutral_names",
    }
    preferences.save(replace(settings, make_copy=False))
    assert not preferences.load().make_copy and preferences.load().neutral_names
    assert list(profile.parent.iterdir()) == [profile]
    if os.name == "posix":
        assert profile.stat().st_mode & 0o077 == 0


@pytest.mark.parametrize("key,value", [
    ("make_copy", 0), ("neutral_names", "false"), ("keep_age", None),
    ("target_date", "2025-02-29"), ("target_date", "2085-01-01"),
    ("target_date", "20251212"), ("version", True), ("version", 2),
])
def test_invalid_data_never_enables_options(profile, key, value):
    preferences.save(Preferences())
    data = json.loads(profile.read_bytes())
    data[key] = value
    profile.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError):
        preferences.load()


@pytest.mark.parametrize("raw", [b"[]", b"{}", b"bad", b"\xff", b"[" * 3500, b" " * 4097])
def test_corruption_and_limits(profile, raw):
    profile.parent.mkdir()
    profile.write_bytes(raw)
    with pytest.raises(ValueError):
        preferences.load()


def test_failed_save_preserves_last_good_values(profile, monkeypatch):
    preferences.save(Preferences(make_copy=True))
    old = profile.read_bytes()
    def fail(stream):
        raise OSError("disk unavailable")
    monkeypatch.setattr(storage, "sync", fail)
    with pytest.raises(OSError):
        preferences.save(Preferences())
    assert profile.read_bytes() == old
    assert list(profile.parent.iterdir()) == [profile]


def test_profile_location_is_user_scoped(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    folder = tmp_path / "Library/Application Support" if sys.platform == "darwin" else tmp_path
    assert preferences.settings_path() == folder / APP_NAME / "preferences.json"


def test_restart_in_another_process(root, tmp_path):
    """Exercise a real Tk shutdown, not just deserialization in one interpreter."""
    env = dict(os.environ, LOCALAPPDATA=str(tmp_path), XDG_CONFIG_HOME=str(tmp_path),
               HOME=str(tmp_path), USERPROFILE=str(tmp_path))
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
    script = """
from pathlib import Path
from datetime import date
import sys
import tkinter as tk
from edf_deid import gui, preferences
assert preferences.settings_path().is_relative_to(Path(sys.argv[1]))
root = tk.Tk()
root.withdraw()
app = gui.App(root)
if sys.argv[2] == 'first':
    assert not app.v_copy.get()
    app.v_subject.set('DO-NOT-STORE')
    app.k_copy.invoke()
    app.k_verify.invoke()
    app.date.set(date(2007, 1, 2))
else:
    opts = app._gather_options()
    assert opts.make_copy and opts.neutral_names and opts.verify_all
    assert opts.target_date == date(2007, 1, 2)
    assert not app.v_subject.get() and not app.v_folder.get()
app.on_close()
"""
    for phase in ("first", "second"):
        subprocess.run([sys.executable, "-c", script, str(tmp_path), phase],
                       check=True, timeout=40, env=env)
