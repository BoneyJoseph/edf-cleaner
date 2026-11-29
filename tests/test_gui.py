"""Behaviour of the window itself. Needs a display: runs on GitHub's Windows
machine and under a virtual display (xvfb); skipped elsewhere."""

import time
from pathlib import Path

import pytest

tk = pytest.importorskip("tkinter")


@pytest.fixture
def app(monkeypatch):
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    from edf_deid import gui
    a = gui.App(root)
    yield a
    root.destroy()


def pump(app, until, timeout=10.0):
    end = time.time() + timeout
    while time.time() < end:
        app.root.update()
        if until():
            return True
        time.sleep(0.02)
    return False


def select(app, folder: Path):
    app.v_folder.set(str(folder))
    assert pump(app, lambda: app.summary is not None and not app._scan_running)


def test_button_text_follows_selection(app, tmp_path):
    from conftest import make_edf
    for i in range(3):
        make_edf(tmp_path / f"n{i}.edf", edfplus=True)
    assert str(app.b_run.cget("text")) == "Clean" and app.b_run.instate(["disabled"])
    select(app, tmp_path)
    assert str(app.b_run.cget("text")) == "Clean 3 files"
    app.v_copy.set(True)
    assert pump(app, lambda: str(app.b_run.cget("text")) == "Clean 3 files as copies")


def test_edfplus_options_grey_out_for_plain_edf(app, tmp_path):
    from conftest import make_edf
    make_edf(tmp_path / "p.edf")
    select(app, tmp_path)
    assert app.k_sex.instate(["disabled"]) and app.k_age.instate(["disabled"])
    assert app.k_annot.instate(["disabled"])


def test_annotation_option_available_without_edfplus_marker(app, tmp_path):
    from conftest import make_edf
    make_edf(tmp_path / "x.edf", edfplus=True, reserved="", annotations=[(1, "note")])
    select(app, tmp_path)
    assert app.k_sex.instate(["disabled"])          # no EDF+ subfields
    assert not app.k_annot.instate(["disabled"])    # but annotations can be removed


def test_unreadable_files_show_warning_chip(app, tmp_path):
    from conftest import make_edf
    make_edf(tmp_path / "ok.edf")
    (tmp_path / "bad.edf").write_bytes(b"junk" * 100)
    select(app, tmp_path)
    assert app.b_alert.winfo_manager() == "grid"
    assert str(app.b_alert.cget("text")) == "1"
    assert "bad.edf" in app._bad_tooltip()


def test_rejected_drop_does_not_lose_the_scan(app, tmp_path):
    from conftest import make_edf
    make_edf(tmp_path / "a.edf")
    app.v_folder.set(str(tmp_path))
    app._start_scan()                                # scanning now
    class E:                                         # a drop of a .txt file
        data = str(tmp_path / "notes.txt")
        action = "copy"
    (tmp_path / "notes.txt").write_text("x")
    app._on_drop(E())
    assert pump(app, lambda: app.summary is not None)
    assert str(app.b_run.cget("text")) == "Clean 1 file"


def test_run_and_cancel(app, tmp_path, monkeypatch):
    from conftest import make_edf
    from tkinter import messagebox
    for i in range(6):
        make_edf(tmp_path / f"n{i}.edf")
    select(app, tmp_path)
    asked = []
    monkeypatch.setattr(messagebox, "askyesno",
                        lambda *a, **k: asked.append((a[1], k.get("default"))) or
                        ("Open the folder" not in a[1]))
    from edf_deid import core
    orig = core.deidentify_file
    monkeypatch.setitem(core.run_batch.__globals__, "deidentify_file",
                        lambda item, opts: (time.sleep(0.25), orig(item, opts))[1])
    app._start()
    assert pump(app, lambda: app.b_cancel.winfo_manager() == "grid")
    assert app.b_run.winfo_manager() == ""           # Clean replaced by Cancel
    app._cancel()
    assert pump(app, lambda: app.worker is None, timeout=15)
    assert app.b_run.winfo_manager() == "grid"
    final = asked[-1]
    assert "Open the folder now?" in final[0] and final[1] == "no"   # defaults to No
    assert str(app.l_status.cget("text")).startswith("Stopped")


def test_failure_after_writing_is_flagged_in_summary(app, tmp_path, monkeypatch):
    from conftest import make_edf
    from tkinter import messagebox
    from edf_deid import core
    make_edf(tmp_path / "a.edf")
    select(app, tmp_path)
    shown = []
    monkeypatch.setattr(messagebox, "askyesno",
                        lambda *a, **k: shown.append(a[1]) or ("Open the folder" not in a[1]))
    def boom(item, opts):
        raise core.WriteFailure("disk error", original_changed=True)
    monkeypatch.setitem(core.run_batch.__globals__, "deidentify_file", boom)
    app._start()
    assert pump(app, lambda: app.worker is None and shown and "Open the folder" in shown[-1])
    assert "may be partly changed" in shown[-1] and "left unchanged" not in shown[-1]
