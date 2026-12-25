"""Regression coverage for the editor, calendar, and private CSV publication."""

import csv
import os
from concurrent.futures import CancelledError
from datetime import date, datetime
from decimal import Decimal as D
from types import SimpleNamespace

import pytest

tk = pytest.importorskip("tkinter")
from test_gui import app, open_editor, pump, root  # noqa: F401, E402

from edf_deid import annot_gui as ui, storage  # noqa: E402
from edf_deid.annotations import Annotation, AnnotationDoc  # noqa: E402
from edf_deid.datepicker import DatePicker  # noqa: E402


@pytest.mark.parametrize("value", ["1:00:2e3", "02:00:NaN", "1_2:00", "1:60",
                                   "-1:00", "12:22:-1", "12:30:60", "9" * 5000 + ":00"])
def test_invalid_time_input(value):
    with pytest.raises(ValueError):
        ui.parse_time(value)


def test_fractional_seconds_and_invalid_duration():
    assert ui.parse_time("25:53:45.001238") == D("93225.001238")
    assert ui._duration(".125") == D("0.125")
    for t in ("NaN", "-Infinity", "1e99999999", "1e-99999999"):
        with pytest.raises(ValueError):
            ui._duration(t)


def test_delayed_recording_does_not_allocate_an_unbounded_calendar():
    doc = SimpleNamespace(start=datetime(2020, 1, 1),
                          display_digits=6, length=D("1e35"))
    dialog = SimpleNamespace(clock_mode=True, doc=doc)
    assert ui.AnnotationDialog._days(dialog) == []


def test_csv_treats_user_text_as_text_and_preserves_decimal_times(edf_factory, tmp_path):
    doc = AnnotationDoc.load(edf_factory())
    text = ['=1+1', ' @sum(1)', '+123', '-55', '\ufeff＝1', '\t1', 'Tracé,"α"\nSecond line']
    rows = tuple(Annotation(D("0.000244140625"), None, label) for label in text)
    dst = tmp_path / "safe.csv"
    assert ui._export_csv(doc, rows, dst) == len(rows)
    with dst.open(encoding="utf-8-sig", newline="") as f:
        out = list(csv.DictReader(f))
    assert [r["annotation"] for r in out] == ["'" + t for t in text[:-1]] + [text[-1]]
    assert all(r["seconds_from_start"] == "0.000244140625" for r in out)
    assert rows[0].text == text[0]


def test_csv_rejects_alias_and_overwrite_race(edf_factory, tmp_path, monkeypatch):
    doc = AnnotationDoc.load(edf_factory())
    dst = tmp_path / "x.csv"
    before = doc.path.read_bytes()
    os.link(doc.path, dst)
    with pytest.raises(OSError):
        ui._export_csv(doc, (), dst)
    assert doc.path.read_bytes() == before
    dst.unlink()
    dst.write_bytes(b"old")
    original = storage.sync

    def race(stream):
        original(stream)
        dst.write_bytes(b"new unrelated text")

    monkeypatch.setattr(storage, "sync", race)
    with pytest.raises(OSError, match="destination changed"):
        ui._export_csv(doc, (), dst)
    assert dst.read_bytes() == b"new unrelated text"
    assert not list(tmp_path.glob("*.part"))


def test_cancel_csv_keeps_previous_file_and_cleans_temp(edf_factory, tmp_path):
    doc = AnnotationDoc.load(edf_factory())
    dst = tmp_path / "x.csv"
    dst.write_bytes(b"old")
    with pytest.raises(CancelledError):
        ui._export_csv(doc, (), dst, should_stop=lambda: True)
    assert dst.read_bytes() == b"old"
    assert not list(tmp_path.glob("*.part"))


def test_calendar_strict_iso_dates():
    for text in ("20240929", "2024-W39-7", "2024-02-30", "1984-01-01"):
        obj = SimpleNamespace(var=SimpleNamespace(get=lambda: text), min_year=1985, max_year=2084)
        with pytest.raises(ValueError):
            DatePicker.get(obj)


def test_popup_leap_year_and_boundaries(app):
    picker = app.date
    picker.set(date(2024, 1, 31))
    picker.open()
    picker._move(1)
    assert picker.selected == date(2024, 2, 29)
    picker._step(1)
    picker._accept(SimpleNamespace(widget=picker.popup))
    assert picker.get() == date(2024, 3, 1) and picker.popup is None
    picker.set(date(1985, 1, 1))
    picker.open()
    assert picker.arrows[-1].instate(["disabled"])
    picker._step(-1)
    assert picker.selected == date(1985, 1, 1)
    picker.state(["disabled"])
    picker.open()
    assert picker.popup is None


def test_auto_rollover_recalculates_after_partial_time(app, edf_factory):
    p = edf_factory(edfplus=True, n_records=120, starttime="23.59.00")
    ed = open_editor(app, p)
    dlg = ui.AnnotationDialog(ed, ed.theme, ed.doc, None, "Event")
    dlg.v_text.set("Spike")
    dlg.v_on_time.set("23:59:01.25")
    dlg.v_off_time.set("23:59")
    assert dlg.v_off_day.get() == dlg.days[1]
    dlg.v_off_time.set("23:59:03.75")
    assert dlg.v_off_day.get() == dlg.days[0] and dlg.v_dur.get() == "2.5"
    dlg.v_on_time.set("24:00:00")
    dlg._ok()
    assert dlg.result is None
    dlg.v_on_time.set("23:59:02")
    dlg.v_dur.set("NaN")
    dlg._ok()
    assert dlg.result is None
    dlg.v_dur.set("2")
    dlg.v_on_time.set("23:59:03")
    dlg._ok()
    assert dlg.result.onset == 3 and dlg.result.duration == 2


def test_duration_edit_keeps_exact_onset_and_record(app, edf_factory):
    p = edf_factory(edfplus=True, annotations=[(1.123456, "Event")])
    ed = open_editor(app, p)
    dlg = ui.AnnotationDialog(ed, ed.theme, ed.doc, ed.work[0], "Event")
    dlg.v_dur.set("0.25")
    dlg._ok()
    assert dlg.result.onset == D("1.123456") and dlg.result.duration == D("0.25")
    assert dlg.result.original_record == 1


def test_filtered_export_preserves_pending_edits(app, edf_factory, tmp_path, monkeypatch):
    p = edf_factory(edfplus=True, annotations=[(1, "Private"), (2, "Event")])
    original = p.read_bytes()
    ed = open_editor(app, p)
    ed.work.append(Annotation(D("3"), None, "Event 2"))
    ed._mark()
    ed.v_filter.set("event")
    dst = tmp_path / "filtered.csv"
    monkeypatch.setattr(ui.filedialog, "asksaveasfilename", lambda **kw: str(dst))
    ed._export()
    ed._close()
    assert ed.saving and ed.winfo_exists() and ed.b_delete.instate(["disabled"])
    assert pump(app, lambda: not ed.saving)
    text = dst.read_text(encoding="utf-8-sig")
    assert "Private" not in text and "Event 2" in text
    assert ed.dirty and len(ed.work) == 3 and original == p.read_bytes()


def test_duplicate_selection_edits_exact_instance(app, edf_factory, monkeypatch):
    ed = open_editor(app, edf_factory(edfplus=True))
    first, second = [Annotation(D("1"), None, "Same") for _ in range(2)]
    ed.work = [first, second]
    ed.v_filter.set("same")
    ed.tree.selection_set(ed.tree.get_children()[1])
    replacement = Annotation(D("1"), None, "New")
    monkeypatch.setattr(ui, "AnnotationDialog", lambda *a: SimpleNamespace(result=replacement))
    monkeypatch.setattr(ed, "wait_window", lambda dlg: None)
    ed._edit()
    assert ed.work[0] is first and ed.work[1] is replacement
    assert ed.v_filter.get() == "" and ed._selected() == [replacement]


def test_stop_during_planning_cancels_close(app, edf_factory, monkeypatch):
    p = edf_factory(edfplus=True, annotations=[(1, "Event")])
    old = p.read_bytes()
    ed = open_editor(app, p)
    ed.work.clear()
    ed._mark()
    monkeypatch.setattr(ui.messagebox, "askyesnocancel", lambda *a, **kw: True)
    ed._close()
    assert ed.saving and ed.b_stop.winfo_manager() == "grid"
    ed._stop()
    assert pump(app, lambda: not ed.saving)
    assert ed.dirty and ed.winfo_exists() and old == p.read_bytes()
    ed._close()
    assert pump(app, lambda: not ed.winfo_exists())
    assert AnnotationDoc.load(p).annotations == []
