"""Application boundaries and desktop regression tests with synthetic data."""
from pathlib import Path
from types import SimpleNamespace

import pytest

from edf_deid import cli, core, gui, review
from test_gui import app, pump, root, select  # noqa: F401


@pytest.mark.parametrize("value", ["20250212", "2025-W07-6", "2025-02-29"])
def test_cli_strict_calendar(value):
    with pytest.raises(SystemExit) as exc:
        cli.main([".", "-d", value])
    assert exc.value.code == 2


def test_no_abbreviated_overwrite_flag(tmp_path, edf_factory):
    p = edf_factory()
    original = p.read_bytes()
    with pytest.raises(SystemExit):
        cli.main([str(tmp_path), "--ye"])
    assert p.read_bytes() == original


def test_cli_confirmation_locks_reviewed_identity(tmp_path, edf_factory, monkeypatch):
    p = edf_factory()
    expected = b""
    def confirm(_):
        nonlocal expected
        q = edf_factory("new.edf", seed=44)
        expected = q.read_bytes()
        q.replace(p)
        return "yes"
    monkeypatch.setattr("builtins.input", confirm)
    assert cli.main([str(tmp_path)]) == 2
    assert p.read_bytes() == expected


def test_cli_eof_preserves_file(tmp_path, edf_factory, monkeypatch):
    p = edf_factory()
    original = p.read_bytes()
    def eof(_):
        raise EOFError
    monkeypatch.setattr("builtins.input", eof)
    assert cli.main([str(tmp_path)]) == 1
    assert p.read_bytes() == original


def test_log_control_characters(capsys):
    cli._report("a\n\x1b[1mb\u202etest")
    captured = capsys.readouterr().out
    assert captured.count("\n") == 1 and "\x1b" not in captured and "\u202e" not in captured


def test_review_tracks_every_outcome(edf_factory):
    paths = [edf_factory(f"r{i}.edf") for i in range(5)]
    paths[-1].write_bytes(b"invalid")
    summary = core.scan(paths)
    batch = core.BatchResult(files=[
        core.FileResult(paths[0], output=paths[0]),
        core.FileResult(paths[1], output=Path("copy.edf"), warnings=["Check clock"]),
        core.FileResult(paths[2], error="disk fault", changed=True),
    ], cancelled=True, total=4)
    rows = list(review.results(summary, batch))
    assert [status for _, status, _ in rows] == ["Cleaned", "Review", "Check file", "Not run", "Skipped"]
    assert "copy.edf" in rows[1][2] and "Check clock" in rows[1][2]
    assert review.size_label(1024**3) == "1.0 GiB"


def test_full_asset_decoding():
    from PIL import Image
    for path in gui.ASSETS.rglob("*.png"):
        with Image.open(path) as im:
            im.verify()
    with Image.open(gui.ASSETS / "app-icon.ico") as ico:
        for size in (16, 20, 24, 32, 40, 48, 64, 96, 128, 256):
            art = ico.ico.getimage((size, size))
            assert art.size == (size, size)
            assert art.convert("L").getextrema()[0] < 60 and art.convert("L").getextrema()[1] > 220


def test_default_copy_retains_source_and_shows_results(app, tmp_path, edf_factory, monkeypatch):
    p = edf_factory("original.edf", edfplus=True, annotations=[(1, "Event")])
    before = p.read_bytes()
    select(app, tmp_path)
    monkeypatch.setattr(gui, "_open_in_explorer", lambda *a: None)
    app.v_annot.set(True)
    app.v_verify.set(True)
    app.v_time.set(True)
    app.v_shift.set(True)
    app._start()
    assert pump(app, lambda: app.worker is None and app._last)
    out = tmp_path / "recording_000001_deid.edf"
    assert out.is_file() and p.read_bytes() == before
    assert core.read_header(out).raw[core.STARTTIME] == b"00.00.00"
    assert core.count_annotations(core.read_header(out)) == 0
    app._results()
    view = next(w for w in app.root.winfo_children() if isinstance(w, review.FileReview))
    assert view.remove is None and len(view.paths) == 1
    view.destroy()
    app._clear()
    assert app._last is None and app.summary is None and app.b_run.instate(["disabled"])


def test_selection_can_remove_multiple_without_deleting(app, tmp_path, edf_factory):
    paths = [edf_factory(f"{i}.edf") for i in range(3)]
    select(app, tmp_path)
    app._review()
    view = next(w for w in app.root.winfo_children() if isinstance(w, review.FileReview))
    view.tree.selection_set(view.tree.get_children()[:2])
    view._remove()
    assert pump(app, lambda: app.summary is not None)
    assert app.sel_files == paths[2:] and app.e_folder.instate(["readonly"])
    assert all(p.exists() for p in paths)
    app._clear()
    assert app.e_folder.instate(["!readonly"])


def test_add_files_and_missing_recordings(app, tmp_path, edf_factory, monkeypatch):
    a = edf_factory()
    missing = tmp_path / "gone.edf"
    app._use_files([a])
    monkeypatch.setattr(gui.filedialog, "askopenfilenames", lambda **kw: [str(missing), str(a)])
    app._browse_files()
    assert pump(app, lambda: app.summary is not None)
    assert len(app.summary.files) == 2 and app.summary.bad[0][0] == missing
    assert app.summary.valid == 1 and app.b_alert.winfo_manager() == "grid"


def test_invalid_fields_disable_clean(app, tmp_path, edf_factory):
    edf_factory()
    select(app, tmp_path)
    app.v_subject.set("Patient\nX")
    assert app.b_run.instate(["disabled"])
    app.v_subject.set("ResearchID")
    app.date.var.set("2025-02-29")
    assert app.b_run.instate(["disabled"])
    app.date.var.set("2024-02-29")
    assert app.b_run.instate(["!disabled"])


def test_loading_can_be_cancelled(app, edf_factory, monkeypatch):
    import threading
    from edf_deid.annotations import AnnotationDoc
    p = edf_factory()
    gate = threading.Event()
    orig = AnnotationDoc.load
    def slow(path, **kwargs):
        gate.wait(4)
        return orig(path, **kwargs)
    monkeypatch.setattr(AnnotationDoc, "load", staticmethod(slow))
    app.open_editor(p)
    app._cancel()
    gate.set()
    assert pump(app, lambda: not app._opening)
    assert app.editor is None and app.b_run.winfo_manager() == "grid"


def test_drops_are_never_moves(app, edf_factory):
    p = edf_factory("a recording.edf")
    ev = SimpleNamespace(data=app.root.tk.call("list", str(p)), action="move")
    assert app._on_drop(ev) == "copy"
    assert app.sel_files == [p]
    ev.data = "{invalid"
    assert app._on_drop(ev) == "refuse_drop"
    assert app.sel_files == [p]


def test_scan_error_recovers(app, tmp_path, monkeypatch, edf_factory):
    edf_factory()
    actual = gui.find_edf_files
    def failed(*args, **kwargs):
        raise ValueError("Bad path")
    monkeypatch.setattr(gui, "find_edf_files", failed)
    app.v_folder.set(str(tmp_path))
    assert pump(app, lambda: app.l_source.cget("text") == "Bad path")
    assert app.b_run.instate(["disabled"]) and not app._scan_running
    monkeypatch.setattr(gui, "find_edf_files", actual)
    select(app, tmp_path)
    assert app.b_run.instate(["!disabled"])


def test_csv_preserves_table_order(edf_factory, tmp_path):
    from edf_deid.annot_gui import _export_csv
    from edf_deid.annotations import AnnotationDoc

    doc = AnnotationDoc.load(edf_factory(edfplus=True, annotations=[(1, "Later"), (2, "First")]))
    out = tmp_path / "shown.csv"
    assert _export_csv(doc, tuple(reversed(doc.annotations)), out) == 2
    rows = out.read_text(encoding="utf-8-sig").splitlines()
    assert rows[1].endswith(",First") and rows[2].endswith(",Later")


def test_pack_cancellation_and_private_rewrite(edf_factory):
    import sys
    from decimal import Decimal
    from concurrent.futures import CancelledError
    from edf_deid.annotations import Annotation, AnnotationDoc

    p = edf_factory(edfplus=True, ann_spr=6)
    if sys.platform != "win32":
        p.chmod(0o640)
    doc = AnnotationDoc.load(p)
    work = [Annotation(Decimal("1"), None, "Force a wider channel")]
    with pytest.raises(CancelledError):
        doc._pack(work, should_stop=lambda: True)
    assert doc.save(work) == "rewrite"
    if sys.platform != "win32":
        assert p.stat().st_mode & 0o077 == 0


def test_append_after_folder_review(app, tmp_path, edf_factory, monkeypatch):
    first = edf_factory("first.edf")
    select(app, tmp_path)
    other = edf_factory("later.edf")
    ignored = edf_factory("not-added.edf")
    monkeypatch.setattr(gui.filedialog, "askopenfilenames", lambda **kw: [str(other)])
    app._browse_files()
    assert pump(app, lambda: app.summary is not None)
    assert set(app.summary.files) == {first, other}
    assert ignored not in app.sel_files


@pytest.mark.parametrize("frozen,args,cli_expected", [
    (True, [], False), (True, ["A B.edf", "C.edf"], False),
    (False, [], False), (False, ["."], True), (True, [".", "--copy"], True),
])
def test_entry_points(monkeypatch, frozen, args, cli_expected):
    import sys
    from edf_deid import __main__ as entry
    called = []
    monkeypatch.setattr(sys, "argv", ["app", *args])
    monkeypatch.setattr(sys, "frozen", frozen, raising=False)
    monkeypatch.setattr(gui, "main", called.append)
    monkeypatch.setattr(cli, "main", lambda: 7)
    if cli_expected:
        with pytest.raises(SystemExit) as exc:
            entry.main()
        assert exc.value.code == 7 and not called
    else:
        entry.main()
        assert called == [args]


def test_small_display_keeps_commands_reachable(app, root, monkeypatch):
    monkeypatch.setattr(gui, "_work_area", lambda r: (0, 0, 760, 540))
    old_size = root.minsize()
    try:
        gui._place_window(root, app)
        root.update()
        canvas = next(w for w in root.winfo_children() if isinstance(w, gui.tk.Canvas))
        assert canvas.xview()[1] < 1 and canvas.yview()[1] < 1
        canvas.yview_moveto(1)
        canvas.xview_moveto(1)
        root.update()
        assert app.b_run.winfo_rooty() < root.winfo_rooty() + root.winfo_height()
        assert app.b_run.winfo_rootx() < root.winfo_rootx() + root.winfo_width()
    finally:
        for w in root.winfo_children():
            if isinstance(w, (gui.tk.Canvas, gui.ttk.Scrollbar)):
                w.destroy()
        root.minsize(*old_size)
        root.geometry("")


def test_cli_preview_then_numbered_copy(tmp_path, edf_factory, capsys):
    p = edf_factory(edfplus=True, annotations=[(1, "review event")])
    raw = p.read_bytes()
    args = [str(tmp_path), "--copy", "--neutral-names", "--verify-all", "--clear-time"]
    dest = tmp_path / "recording_000001_deid.edf"
    assert cli.main([*args, "--dry-run"]) == 0
    assert dest.name in capsys.readouterr().out and not dest.exists()
    assert cli.main(args) == 0
    assert "annotations kept" in capsys.readouterr().out
    expected = dest.read_bytes()
    assert expected[176:184] == b"00.00.00"
    assert cli.main(args) != 0
    assert p.read_bytes() == raw and dest.read_bytes() == expected


def test_cli_bad_file_blocks_overwrite_and_preview(tmp_path, edf_factory, monkeypatch):
    p = edf_factory()
    raw = p.read_bytes()
    (tmp_path / "broken.edf").write_bytes(b"invalid")
    monkeypatch.setattr("builtins.input", lambda *_: pytest.fail("unsafe confirmation"))
    assert cli.main([str(tmp_path)]) == 3
    assert cli.main([str(tmp_path), "--dry-run"]) == 3
    assert cli.main([str(tmp_path), "--neutral-names"]) == 2
    assert p.read_bytes() == raw


def test_cli_interrupt_stops_safely(tmp_path, edf_factory, monkeypatch, capsys):
    import signal
    p = edf_factory()
    raw = p.read_bytes()
    old = signal.getsignal(signal.SIGINT)
    def interrupted(*args, **kw):
        handler = signal.getsignal(signal.SIGINT)
        handler(signal.SIGINT, None)
        assert kw["should_stop"]()
        return core.BatchResult(cancelled=True)
    monkeypatch.setattr(cli, "run_batch", interrupted)
    assert cli.main([str(tmp_path), "--copy"]) == 130
    assert "Cancelled" in capsys.readouterr().err
    assert signal.getsignal(signal.SIGINT) == old
    assert p.read_bytes() == raw


def test_tooltip_and_keyboard_paste(app, root, monkeypatch):
    root.update()
    tip = gui.Tooltip(app.e_subject, lambda: "Study code", delay=1)
    tip._schedule()
    assert pump(app, lambda: tip._tip is not None)
    tip._hide()
    assert tip._tip is None and tip._job is None
    # Inspect the real entry menu without posting a modal native popup.
    pasted = []
    def inspect(menu, x, y, *args):
        assert menu.entrycget(0, "state") == "disabled"
        assert menu.entrycget(2, "state") == "normal"
        pasted.append(menu.entrycget(2, "label"))
        menu.invoke(2)
    monkeypatch.setattr(gui.tk.Menu, "tk_popup", inspect)
    app.e_subject.bind("<<Paste>>", lambda e: app.v_subject.set("R42") or "break")
    app.e_subject.focus_force()
    root.update()
    app.e_subject.event_generate("<Shift-F10>")
    root.update()
    assert pasted == ["Paste"] and app.v_subject.get() == "R42"
