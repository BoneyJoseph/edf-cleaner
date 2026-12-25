"""Behaviour of the window itself. Needs a display: runs on GitHub's Windows
machine and under a virtual display (xvfb); skipped elsewhere."""

import time
from pathlib import Path

import pytest

tk = pytest.importorskip("tkinter")


@pytest.fixture(scope="module")
def root():
    """One Tk window for all window tests, as in the real app (one root per
    process). Only a missing display (Linux CI) is a reason to skip."""
    import os
    import sys
    try:
        r = tk.Tk()
    except tk.TclError as e:
        if sys.platform == "win32" or os.environ.get("GITHUB_ACTIONS"):
            raise
        pytest.skip(f"no display ({e})")
    yield r
    r.destroy()


@pytest.fixture
def app(root, monkeypatch):
    # never block on a real dialog: confirm by default (tests can override)
    from tkinter import messagebox
    monkeypatch.setattr(messagebox, "askyesno", lambda *a, **k: True)
    monkeypatch.setattr(messagebox, "askyesnocancel", lambda *a, **k: False)
    for name in ("showinfo", "showwarning", "showerror"):
        monkeypatch.setattr(messagebox, name, lambda *a, **k: "ok")
    from edf_deid import gui
    a = gui.App(root)
    yield a
    if a.editor is not None and a.editor.winfo_exists():
        a.editor.destroy()
    for w in root.winfo_children():          # dialogs left open by a failed test
        if isinstance(w, tk.Toplevel):
            w.destroy()
    a.destroy()
    root.update()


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
    assert app.v_copy.get() and app.v_neutral.get()
    assert str(app.b_run.cget("text")) == "Clean 3 files as copies"
    app.v_copy.set(False)
    assert pump(app, lambda: str(app.b_run.cget("text")) == "Clean 3 files")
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
    assert str(app.b_run.cget("text")) == "Clean 1 file as copies"


def test_run_and_cancel(app, tmp_path, monkeypatch):
    from tkinter import messagebox

    from conftest import make_edf
    for i in range(6):
        make_edf(tmp_path / f"n{i}.edf")
    select(app, tmp_path)
    asked = []
    monkeypatch.setattr(messagebox, "askyesno",
                        lambda *a, **k: asked.append((a[1], k.get("default"))) or
                        ("Open the folder" not in a[1]))
    import threading
    from edf_deid import core
    orig = core.deidentify_file
    entered, resume = threading.Event(), threading.Event()
    before = {p: p.read_bytes() for p in tmp_path.iterdir()}

    def first_file(item, opts):
        entered.set()
        if not resume.wait(30):
            raise TimeoutError("The test did not release the worker")
        return orig(item, opts)

    monkeypatch.setattr(core, "deidentify_file", first_file)
    app._start()
    try:
        # Do not race a fast batch against a slow Tk update on a busy runner.
        assert app.b_cancel.winfo_manager() == "grid"
        assert app.b_run.winfo_manager() == ""
        assert entered.wait(15), "The worker never began processing a recording"
        app.b_cancel.invoke()
        assert app.stop_event.is_set() and app.b_cancel.instate(["disabled"])
    finally:
        resume.set()
    assert pump(app, lambda: app.worker is None, timeout=15)
    assert app._last[1].cancelled and not app._last[1].files
    assert {p: p.read_bytes() for p in tmp_path.iterdir()} == before
    assert app.b_run.winfo_manager() == "grid"
    final = asked[-1]
    assert "Open the folder now?" in final[0] and final[1] == "no"   # defaults to No
    assert str(app.l_status.cget("text")).startswith("Stopped")


def test_failure_after_writing_is_flagged_in_summary(app, tmp_path, monkeypatch):
    from tkinter import messagebox

    from conftest import make_edf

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


# --- annotation editor ---------------------------------------------------------

def open_editor(app, path):
    app.open_editor(path)                          # reads in the background
    assert pump(app, lambda: app.editor is not None and app.editor.winfo_exists(), timeout=15)
    ed = app.editor
    pump(app, lambda: ed.winfo_ismapped(), timeout=5)
    return ed


def save_and_wait(app, ed, monkeypatch):
    from tkinter import messagebox
    monkeypatch.setattr(messagebox, "askyesno", lambda *a, **k: True)
    ed._save()
    assert pump(app, lambda: not ed.saving, timeout=15)


def test_editor_bulk_delete_and_save(app, tmp_path, monkeypatch):
    from conftest import make_edf

    from edf_deid.annotations import AnnotationDoc
    p = make_edf(tmp_path / "a.edf", edfplus=True, n_records=20,
                 annotations=[(i + 0.5, "Spike detected") for i in range(10)] +
                             [(12.25, "Seizure onset")])
    ed = open_editor(app, p)
    assert app.b_run.instate(["disabled"])        # no cleaning while the editor is open
    ed.v_filter.set("spike")
    ed.update()
    ed._select_all()
    assert len(ed.tree.selection()) == 10
    ed._delete()                                   # asks to confirm a bulk delete
    assert [a.text for a in ed.work] == ["Seizure onset"]
    save_and_wait(app, ed, monkeypatch)
    assert [a.text for a in AnnotationDoc.load(p).annotations] == ["Seizure onset"]
    assert str(ed.l_status.cget("text")).startswith("Saved")


def test_editor_add_seizure_with_offset(app, tmp_path, monkeypatch):
    from decimal import Decimal

    from conftest import make_edf

    from edf_deid.annot_gui import AnnotationDialog
    from edf_deid.annotations import AnnotationDoc
    p = make_edf(tmp_path / "a.edf", edfplus=True, n_records=120,
                 startdate="05.03.19", starttime="23.59.00")   # crosses midnight
    ed = open_editor(app, p)
    dlg = AnnotationDialog(ed, ed.theme, ed.doc, None, "Add annotation")
    dlg.v_text.set("Seizure")
    dlg.v_on_day.set(dlg._days()[1])               # Day 2
    dlg.v_on_time.set("00:00:10.5")                # 70.5 s after the start
    dlg.v_off_day.set(dlg._days()[1])
    dlg.v_off_time.set("00:00:40")
    assert dlg.v_dur.get() == "29.5"               # offset -> duration
    dlg._ok()
    assert dlg.result.onset == Decimal("70.5") and dlg.result.duration == Decimal("29.5")
    ed.work.append(dlg.result)
    ed._mark()
    save_and_wait(app, ed, monkeypatch)
    got = [(float(a.onset), float(a.duration), a.text) for a in AnnotationDoc.load(p).annotations]
    assert got == [(70.5, 29.5, "Seizure")]


def test_editor_rejects_offset_before_onset(app, tmp_path):
    from conftest import make_edf

    from edf_deid.annot_gui import AnnotationDialog
    p = make_edf(tmp_path / "a.edf", edfplus=True, n_records=60)
    ed = open_editor(app, p)
    dlg = AnnotationDialog(ed, ed.theme, ed.doc, None, "Add annotation")
    dlg.v_text.set("Seizure")
    dlg.v_on_time.set("22:15:50")
    dlg.v_dur.set("-5")
    dlg._ok()
    assert dlg.result is None and "before the onset" in str(dlg.l_err.cget("text"))
    dlg.destroy()


def test_editor_unreadable_data_message_and_cleanup(app, tmp_path, monkeypatch):
    from conftest import make_edf

    from edf_deid import core
    from edf_deid.annotations import AnnotationDoc
    p = make_edf(tmp_path / "a.edf", edfplus=True, annotations=[(1, "Seizure")])
    h = core.read_header(p)
    data = bytearray(p.read_bytes())
    off = h.header_bytes + 3 * h.record_size + 2 * 2 * 128
    data[off + 5: off + 30] = b"+3x\x14" + b"\xff" * 21
    p.write_bytes(bytes(data))
    ed = open_editor(app, p)
    assert "Unreadable annotation data in 1 record" in str(ed.l_note.cget("text"))
    assert ed.b_save.instate(["!disabled"])        # can save without other changes
    save_and_wait(app, ed, monkeypatch)
    assert AnnotationDoc.load(p).unreadable_records == 0
    assert str(ed.l_note.cget("text")) == ""


def test_closing_editor_allows_cleaning_again(app, tmp_path):
    from conftest import make_edf
    p = make_edf(tmp_path / "a.edf", edfplus=True)
    select(app, tmp_path)
    ed = open_editor(app, p)
    assert app.b_run.instate(["disabled"])
    ed._close()
    assert pump(app, lambda: app.b_run.instate(["!disabled"]))
    assert app.editor is None


def test_opening_runs_in_background_with_spinner(app, tmp_path, monkeypatch):
    from conftest import make_edf

    from edf_deid import annotations
    p = make_edf(tmp_path / "a.edf", edfplus=True)
    import threading
    orig = annotations.AnnotationDoc.load.__func__
    gate = threading.Event()                           # hold the read until checked
    def slow(cls, path, **kwargs):
        gate.wait(10)
        return orig(cls, path, **kwargs)
    monkeypatch.setattr(annotations.AnnotationDoc, "load", classmethod(slow))
    app.open_editor(p)
    try:
        app.root.update()
        assert app.editor is None                      # window not blocked: still reading
        assert str(app.l_status.cget("text")).startswith("Opening")
        assert app.spinner.winfo_manager() == "grid" and app.b_run.instate(["disabled"])
    finally:
        gate.set()
    assert pump(app, lambda: app.editor is not None, timeout=10)
    assert app.spinner.winfo_manager() == "" and app.l_status.cget("text") == "Ready"


def test_close_app_asks_about_unsaved_annotations(app, tmp_path, monkeypatch):
    from tkinter import messagebox

    from conftest import make_edf
    p = make_edf(tmp_path / "a.edf", edfplus=True, annotations=[(1, "Spike")])
    ed = open_editor(app, p)
    ed.work = []
    ed._mark()
    asked = []
    monkeypatch.setattr(messagebox, "askyesnocancel",
                        lambda *a, **k: asked.append(a[1]) or None)      # Cancel
    destroyed = []
    monkeypatch.setattr(app.root, "destroy", lambda: destroyed.append(1))
    app.on_close()
    assert asked and not destroyed and ed.winfo_exists()                  # stays open
    ed.saving = True
    app.on_close()                                                        # save running
    assert not destroyed
    ed.saving = False
    monkeypatch.setattr(messagebox, "askyesnocancel", lambda *a, **k: False)  # Don't save
    app.on_close()
    assert destroyed


def test_export_error_is_reported(app, tmp_path, monkeypatch):
    from tkinter import filedialog, messagebox

    from conftest import make_edf
    p = make_edf(tmp_path / "a.edf", edfplus=True, annotations=[(1, "Spike")])
    ed = open_editor(app, p)
    shown = []
    monkeypatch.setattr(messagebox, "showerror", lambda *a, **k: shown.append(a[1]))
    monkeypatch.setattr(filedialog, "asksaveasfilename",
                        lambda **k: str(tmp_path / "missing_dir" / "x.csv"))
    ed._export()
    assert pump(app, lambda: not ed.saving)
    assert shown and "could not be exported" in shown[0]
    monkeypatch.setattr(filedialog, "asksaveasfilename", lambda **k: str(tmp_path / "ok.csv"))
    ed._export()
    assert pump(app, lambda: not ed.saving)
    assert "Spike" in (tmp_path / "ok.csv").read_text(encoding="utf-8-sig")


def test_offset_after_midnight_moves_to_next_day(app, tmp_path):
    from decimal import Decimal

    from conftest import make_edf

    from edf_deid.annot_gui import AnnotationDialog
    p = make_edf(tmp_path / "a.edf", edfplus=True, n_records=600,
                 startdate="05.03.19", starttime="23.55.00")
    ed = open_editor(app, p)
    dlg = AnnotationDialog(ed, ed.theme, ed.doc, None, "Add annotation")
    dlg.v_text.set("Seizure")
    dlg.v_on_time.set("23:58:00")                    # Day 1
    dlg.v_off_time.set("00:02:00")                   # same day picked -> moves to Day 2
    assert dlg.v_off_day.get() == dlg._days()[1] and dlg.v_dur.get() == "240"
    dlg._ok()
    assert dlg.result.onset == Decimal(180) and dlg.result.duration == Decimal(240)


def test_text_only_edit_keeps_exact_times(app, tmp_path):
    from decimal import Decimal

    from conftest import make_edf

    from edf_deid.annot_gui import AnnotationDialog
    p = make_edf(tmp_path / "a.edf", edfplus=True, annotations=[(2.123456, "Seizure Dr X")])
    ed = open_editor(app, p)
    old = ed.work[0]
    dlg = AnnotationDialog(ed, ed.theme, ed.doc, old, "Edit annotation")
    dlg.v_text.set("Seizure")
    dlg._ok()
    assert dlg.result.onset == Decimal("2.123456")   # not rounded to 2.123


def test_selection_invalidated_during_debounce(app, tmp_path, edf_factory):
    p = edf_factory()
    before = p.read_bytes()
    select(app, tmp_path)
    app.v_folder.set(str(tmp_path / "new"))
    assert app.summary is None and app.b_run.instate(["disabled"])
    app._start()
    assert app.worker is None and p.read_bytes() == before


def test_files_added_after_scan_are_not_selected(app, tmp_path, edf_factory):
    first = edf_factory()
    app.v_copy.set(False)
    select(app, tmp_path)
    late = edf_factory("later.edf")
    before = late.read_bytes()
    app._start()
    assert pump(app, lambda: app.worker is None)
    assert late.read_bytes() == before and first.read_bytes() != before


def test_reload_error_keeps_pending_edits(app, edf_factory, monkeypatch):
    from edf_deid.annotations import AnnotationDoc
    p = edf_factory(edfplus=True, annotations=[(1, "A")])
    editor = open_editor(app, p)
    editor.dirty = True
    old = editor.work

    def fail(cls, path, **kwargs):
        raise OSError("read failure")

    monkeypatch.setattr(AnnotationDoc, "load", classmethod(fail))
    editor._revert()
    assert pump(app, lambda: not editor.saving)
    assert editor.dirty and editor.work is old


def test_cancel_worker_plan_never_writes(app, edf_factory, monkeypatch):
    from tkinter import messagebox
    p = edf_factory(edfplus=True, annotations=[(1, "A")])
    before = p.read_bytes()
    ed = open_editor(app, p)
    ed.work = []
    ed.dirty = True
    monkeypatch.setattr(messagebox, "askyesno", lambda *args, **kwargs: False)
    ed._save()
    assert pump(app, lambda: not ed.saving)
    assert p.read_bytes() == before and ed.dirty
