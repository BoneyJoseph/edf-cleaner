"""Safety and timing regressions reproduced on 2.2.2. Synthetic recordings only."""

from __future__ import annotations

import os
from datetime import date
from decimal import Decimal as D
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import make_edf

from edf_deid import cli, core
from edf_deid.annotations import Annotation, AnnotationDoc, AnnotationError


def set_block(path, rec, data):
    h = core.read_header(path)
    assert h.annotation_signals == [h.ns - 1]
    size = 2 * h.samples_per_record[-1]
    assert len(data) <= size
    with path.open("r+b") as f:
        f.seek(h.header_bytes + (rec + 1) * h.record_size - size)
        f.write(data.ljust(size, b"\0"))


def eeg_bytes(path):
    """Read all physically present sample bytes, even in incomplete records."""
    h = core.read_header(path)
    assert h.record_size > 0
    data = path.read_bytes()[h.header_bytes :]
    eeg = bytearray()
    for pos in range(0, len(data), h.record_size):
        for i, spr in enumerate(h.samples_per_record):
            if i not in h.annotation_signals:
                eeg += data[pos : pos + spr * 2]
            pos += spr * 2
    return bytes(eeg)


def attempt_save(path, work, doc=None):
    try:
        return (doc or AnnotationDoc.load(path)).save(work)
    except (core.EDFFormatError, AnnotationError, OSError, core.WriteFailure):
        return None


def assert_clean_or_refused(p, marker, copy):
    before = p.read_bytes()
    result = core.run_batch(
        p.parent, core.Options(remove_annotations=True, make_copy=copy), files=[p]
    )
    if result.ok:
        out = result.ok[0].output
        assert marker not in out.read_bytes(), (
            "cleaner reported success with the marker still present"
        )
    else:
        assert result.failed or result.aborted
        assert p.read_bytes() == before
    if copy:
        assert p.read_bytes() == before


# Controls. These also check the synthetic byte extraction method.
def test_control_valid_scrub(tmp_path):
    p = make_edf(tmp_path / "good.edf", edfplus=True, annotations=[(2, "TEST_NOTE")])
    old = eeg_bytes(p)
    r = core.run_batch(tmp_path, core.Options(remove_annotations=True))
    assert len(r.ok) == 1 and r.ok[0].annotations_removed == 1
    assert b"TEST_NOTE" not in p.read_bytes() and eeg_bytes(p) == old


def test_control_real_gaps(tmp_path):
    p = make_edf(tmp_path / "gaps.edf", edfplus=True, discontinuous=True, n_records=3)
    for i, t in enumerate(["0.25", "1.25", "15.75"]):
        set_block(p, i, f"+{t}\x14\x14\x00+{t}\x14TEST_NOTE\x14\x00".encode())
    old = eeg_bytes(p)
    r = core.run_batch(tmp_path, core.Options(remove_annotations=True))
    assert len(r.ok) == 1 and r.ok[0].annotations_removed == 3 and eeg_bytes(p) == old
    assert AnnotationDoc.load(p).record_starts == [D("0.25"), D("1.25"), D("15.75")]


def test_control_rewrite_intact(tmp_path):
    p = make_edf(tmp_path / "good.edf", edfplus=True, ann_spr=6)
    before = eeg_bytes(p)
    assert attempt_save(p, [Annotation(D(1), None, "Force rewrite on a tiny channel")]) == "rewrite"
    assert eeg_bytes(p) == before


# Coverage, consistency and validation.
@pytest.mark.parametrize("copy", [False, True])
def test_underreported_count_never_reports_false_success(tmp_path, copy):
    p = make_edf(
        tmp_path / "stale.edf",
        edfplus=True,
        n_records=6,
        n_records_field=5,
        annotations=[(1, "FIRST"), (5, "TEST_LATE")],
    )
    assert_clean_or_refused(p, b"TEST_LATE", copy)


def test_malformed_onset_cannot_pass_verification(tmp_path):
    p = make_edf(tmp_path / "bad.edf", edfplus=True)
    set_block(p, 1, b"+1TEST_MARKER\x14\x14\x00+1\x14NOTE\x14\x00")
    assert_clean_or_refused(p, b"TEST_MARKER", False)


def test_no_silent_annotation_only_invalid_output(tmp_path):
    # EDF+ 2.2.4 requires a defining event with the timekeeper here.
    p = make_edf(
        tmp_path / "events.edf",
        edfplus=True,
        n_data=0,
        discontinuous=True,
        record_duration=0,
        n_records=2,
    )
    for i in range(2):
        set_block(p, i, f"+{i}\x14\x14TEST_EVENT\x14\x00".encode())
    before = p.read_bytes()
    r = core.run_batch(tmp_path, core.Options(remove_annotations=True))
    if r.ok:
        d = AnnotationDoc.load(p)
        assert b"TEST_EVENT" not in p.read_bytes()
        assert all(len(b.tals[0].texts) > 1 and b.tals[0].texts[1] for b in d.blocks)
    else:
        assert before == p.read_bytes()


def test_no_silent_loss_of_eeg_in_truncated_rewrite(tmp_path):
    p = make_edf(tmp_path / "tail.edf", edfplus=True, ann_spr=6)
    p.write_bytes(p.read_bytes()[:-2])  # two NUL padding bytes only
    before = p.read_bytes()
    eeg = eeg_bytes(p)
    assert len(eeg) == 3072
    mode = attempt_save(p, [Annotation(D(1), None, "Longer than the 12 byte block")])
    assert eeg_bytes(p) == eeg, "the last record's 512 intact sample bytes disappeared"
    if mode is None:
        assert p.read_bytes() == before


def test_no_silent_loss_of_complete_record_in_rewrite(tmp_path):
    p = make_edf(tmp_path / "trailing.edf", edfplus=True, n_records_field=5, ann_spr=6)
    eeg = eeg_bytes(p)
    attempt_save(p, [Annotation(D(1), None, "Longer than the 12 byte block")])
    assert eeg_bytes(p) == eeg


def test_same_date_does_not_expose_birthdate(tmp_path):
    p = make_edf(tmp_path / "same.edf", edfplus=True, patient="TEST F 04-MAY-1980 TEST")
    old = p.read_bytes()
    r = core.run_batch(tmp_path, core.Options(target_date=date(2019, 3, 5), keep_age=True))
    if r.ok:
        assert b"04-MAY-1980" not in p.read_bytes()[core.PATIENT]
    else:
        assert old == p.read_bytes()


def test_capacity_error_caught_before_mixed_batch_writes(tmp_path):
    a = make_edf(tmp_path / "a.edf")
    b = make_edf(tmp_path / "b.edf", edfplus=True)
    before = [a.read_bytes(), b.read_bytes()]
    try:
        r = core.run_batch(tmp_path, core.Options(subject_id="A" * 65, keep_age=True))
        assert r.aborted or r.failed
    except ValueError:
        pass
    assert before == [a.read_bytes(), b.read_bytes()]


def test_invalid_date_still_preserves_valid_time(tmp_path):
    p = make_edf(tmp_path / "date.edf", startdate="xx.yy.zz", starttime="11.22.33")
    r = core.run_batch(tmp_path, core.Options())
    if r.ok:
        assert p.read_bytes()[core.STARTTIME] == b"11.22.33"


# Detect stale files and partial writes. These changes happen on temporary test data.
def test_editor_rejects_replaced_source_even_same_size(tmp_path):
    p = make_edf(tmp_path / "old.edf", edfplus=True, ann_spr=128, annotations=[(1, "NOTE")])
    doc = AnnotationDoc.load(p)
    q = make_edf(tmp_path / "new.edf", n_data=3, spr=128, seed=77)
    assert q.stat().st_size == p.stat().st_size
    q.replace(p)
    before = p.read_bytes()
    mode = attempt_save(p, [], doc)
    assert p.read_bytes() == before and mode is None, (
        "saved old annotation offsets into replacement EEG"
    )


def test_cleaner_rejects_replaced_source_before_first_write(tmp_path):
    p = make_edf(
        tmp_path / "old.edf",
        edfplus=True,
        ann_spr=128,
        annotations=[(1, "NOTE")],
        signal_reserved="VENDOR DATA",
    )
    q = make_edf(tmp_path / "new.edf", n_data=3, spr=128, seed=123)
    assert q.stat().st_size == p.stat().st_size
    expected = q.read_bytes()
    opts = core.Options()
    items, _ = core.plan([p], opts)
    q.replace(p)
    try:
        core.deidentify_file(items[0], opts)
    except (core.EDFFormatError, OSError, core.WriteFailure, ValueError):
        pass
    assert p.read_bytes() == expected


def test_check_annotation_bytes_after_writing(tmp_path, monkeypatch):
    p = make_edf(tmp_path / "verify.edf", edfplus=True, annotations=[(1, "TEST_NOTE")])
    real_fsync = os.fsync
    h = core.read_header(p)
    offset = h.header_bytes + 2 * h.record_size - 120
    old = p.read_bytes()[offset : offset + 120]

    def fault(fd):
        real_fsync(fd)
        # Fault-injection model of one block that failed to persist.
        with p.open("r+b") as f:
            f.seek(offset)
            f.write(old)

    monkeypatch.setattr(core.os, "fsync", fault)
    r = core.run_batch(tmp_path, core.Options(remove_annotations=True))
    assert r.failed or b"TEST_NOTE" not in p.read_bytes(), "success despite failed block read-back"


def test_copy_destination_is_preserved_without_consent(tmp_path):
    p = make_edf(tmp_path / "a.edf")
    dst = make_edf(tmp_path / "a_deid.edf", seed=17, patient=b"PREVIOUS OUTPUT")
    old = dst.read_bytes()
    core.run_batch(tmp_path, core.Options(make_copy=True), files=[p])
    assert dst.read_bytes() == old


def test_existing_output_survives_failed_verification(tmp_path, monkeypatch):
    p = make_edf(tmp_path / "a.edf")
    dst = make_edf(tmp_path / "a_deid.edf", seed=33, patient=b"PREVIOUS OUTPUT")
    before = dst.read_bytes()
    real = core.read_header

    def fail_verification(path):
        if Path(path) != p:
            raise core.EDFFormatError("simulated read-back failure")
        return real(path)

    monkeypatch.setattr(core, "read_header", fail_verification)
    r = core.run_batch(tmp_path, core.Options(make_copy=True), files=[p])
    assert r.failed or r.aborted
    assert dst.exists() and dst.read_bytes() == before


def test_explicit_copy_inputs_do_not_overwrite_each_other(tmp_path):
    p = make_edf(tmp_path / "r.edf", seed=10)
    q = make_edf(tmp_path / "r_deid.edf", seed=20)
    before = [p.read_bytes(), q.read_bytes()]
    core.run_batch(tmp_path, core.Options(make_copy=True), files=[p, q])
    assert [p.read_bytes(), q.read_bytes()] == before


# EDF+ timing.
def test_repair_preserves_fractional_start_or_refuses(tmp_path):
    pyedflib = pytest.importorskip("pyedflib")
    p = make_edf(tmp_path / "phase.edf", edfplus=True, n_records=5)
    for i in range(5):
        set_block(p, i, f"+{i}.25\x14\x14\x00".encode())
    with pyedflib.EdfReader(str(p)):
        pass
    set_block(p, 2, b"bad")
    before = p.read_bytes()
    try:
        d = AnnotationDoc.load(p)
        mode = attempt_save(p, d.annotations, d)
    except (core.EDFFormatError, AnnotationError):
        mode = None
    if mode is None:
        assert p.read_bytes() == before
        return
    assert AnnotationDoc.load(p).record_starts == [D(i) + D("0.25") for i in range(5)]
    with pyedflib.EdfReader(str(p)):
        pass


def test_interrupted_data_with_no_timing_channel_is_not_invented(tmp_path):
    p = make_edf(tmp_path / "missing.edf", reserved="EDF+D")
    old = p.read_bytes()
    mode = attempt_save(p, [Annotation(D(1), None, "NEW")])
    assert mode is None and old == p.read_bytes()


def test_rewrite_preserves_record_specific_event(tmp_path):
    p = make_edf(tmp_path / "stim.edf", edfplus=True, discontinuous=True, n_records=3)
    for i, t in enumerate([0, 1, 10]):
        block = f"+{t}\x14\x14\x00".encode()
        if i == 2:
            block += b"+9.9\x14Pre-interval stimulus for record 3\x14\x00"
        set_block(p, i, block)

    def record_of_event(doc):
        a = next(a for a in doc.annotations if "Pre-interval" in a.text)
        return doc.blocks[a.key[0]].record

    doc = AnnotationDoc.load(p)
    assert record_of_event(doc) == 2
    attempt_save(p, doc.annotations + [Annotation(D("0.5"), None, "X" * 130)], doc)
    assert record_of_event(AnnotationDoc.load(p)) == 2


# CLI and GUI helpers. No live display needed.
def test_shift_dry_run_aborts_cleanly(tmp_path, capsys):
    make_edf(tmp_path / "a.edf", startdate="xx.yy.zz")
    code = cli.main([str(tmp_path), "--dry-run", "--shift"])
    result = capsys.readouterr()
    assert code != 0 and "unreadable" in (result.out + result.err).lower()


def test_dry_run_detects_unencodable_header(tmp_path, capsys):
    make_edf(tmp_path / "a.edf", edfplus=True)
    code = cli.main([str(tmp_path), "--dry-run", "--keep-age", "-s", "A" * 65])
    assert code != 0 and "OK " not in capsys.readouterr().out


def test_cli_surfaces_file_date_warning(tmp_path, monkeypatch, capsys):
    make_edf(tmp_path / "a.edf")

    def fail(*a, **kw):
        raise OSError("TEST_TIMESTAMP_FAILURE")

    monkeypatch.setattr(core, "stamp_file_times", fail)
    cli.main([str(tmp_path), "-y"])
    r = capsys.readouterr()
    assert "TEST_TIMESTAMP_FAILURE" in r.out + r.err


def test_negative_elapsed_is_half_second_before_start():
    from edf_deid.annot_gui import fmt_elapsed

    assert fmt_elapsed(D("-0.5")) in ("-0:00:00.500", "-00:00:00.500")


def test_round_clock_before_calculating_day(tmp_path):
    from edf_deid.annot_gui import fmt_clock

    doc = AnnotationDoc.load(make_edf(tmp_path / "t.edf", starttime="23.59.59"))
    assert fmt_clock(doc, D("0.9999")) == "Day 2  00:00:00.000"


def test_csv_export_never_writes_over_source(tmp_path, monkeypatch):
    from edf_deid import annot_gui

    p = make_edf(tmp_path / "x.edf", edfplus=True, annotations=[(1, "TEST_NOTE")])
    doc = AnnotationDoc.load(p)
    ui = SimpleNamespace(
        doc=doc, work=doc.annotations, l_status=SimpleNamespace(configure=lambda **kw: None)
    )
    monkeypatch.setattr(annot_gui.filedialog, "asksaveasfilename", lambda **kw: str(p))
    monkeypatch.setattr(annot_gui.messagebox, "showerror", lambda *args, **kw: None)
    old = p.read_bytes()
    annot_gui.AnnotationEditor._export(ui)
    assert p.read_bytes() == old
