"""Faults, precision and data-preservation checks for annotation editing."""

import os
import shutil
from concurrent.futures import CancelledError
from types import SimpleNamespace
from datetime import timedelta
from decimal import Decimal as D

import pytest

from edf_deid import core, storage
from edf_deid.annotations import Annotation, AnnotationDoc, AnnotationError, fmt_seconds
from edf_deid.timing import Timeline, duration_of


def put_record(p, record, data, channel=0):
    h = core.read_header(p)
    offset, size = h.annotation_ranges[channel]
    assert len(data) <= size
    with p.open("r+b") as f:
        f.seek(h.header_bytes + record * h.record_size + offset)
        f.write(data.ljust(size, b"\0"))


def test_repair_keeps_events_after_damaged_tal_and_extra_padding(edf_factory):
    path = edf_factory(edfplus=True)
    put_record(path, 1, b"+1\x14\x14\0+1.1\x14before\x14\0broken\0"
                        b"+1.2\x14after\x14\0\0\0+1.3\x14last\x14\0")
    doc = AnnotationDoc.load(path)
    assert doc.unreadable_records == 1
    assert [a.text for a in doc.annotations] == ["before", "after", "last"]
    doc.save(doc.annotations)
    assert b"broken" not in path.read_bytes()
    clean = AnnotationDoc.load(path)
    assert clean.unreadable_records == 0
    assert [a.text for a in clean.annotations] == ["before", "after", "last"]


def test_damaged_stamp_never_uses_later_event_as_clock(edf_factory):
    path = edf_factory(edfplus=True)
    put_record(path, 2, b"bad\0+5.5\x14\x14\0+1.9\x14stim\x14\0")
    doc = AnnotationDoc.load(path)
    assert doc.unreadable_records == 1 and doc.record_starts[2] == D(2)
    doc.save(doc.annotations)
    assert AnnotationDoc.load(path).blocks[2].raw.startswith(
        b"+2\x14\x14\0+5.5\x14\x14\0+1.9\x14stim\x14\0")


def test_rewrite_preserves_grouped_and_secondary_annotations(edf_factory):
    p = edf_factory(edfplus=True, n_records=2, spr=60)
    data = bytearray(p.read_bytes())
    # Place one normal channel between two distinct annotation channels.
    data[256:272] = b"EDF Annotations "
    p.write_bytes(data)
    primary = b"+0.00\x14\x14first\x14second\x14\0+0.01\x15.45\x14A\x14B\x14\0"
    secondary = b"+.25\x14other\x14event\x14\0"
    for r in (0, 1):
        put_record(p, r, primary if not r else b"+1.00\x14\x14\0")
        put_record(p, r, secondary, 1)
    doc = AnnotationDoc.load(p)
    assert len(doc.annotations) == 8
    work = [a for a in doc.annotations if not (a.original_record == 1 and a.text == "other")]
    assert doc.save(work + [Annotation(D(1), None, "X" * 220)]) == "rewrite"
    after = AnnotationDoc.load(p)
    assert after.blocks[0].raw.rstrip(b"\0") == primary.rstrip(b"\0")
    assert after.blocks[1].raw == secondary.ljust(120, b"\0")
    assert after.blocks[3].raw == b"+.25\x14event\x14\0".ljust(120, b"\0")
    assert doc.save([a for a in doc.annotations if a.text != "second"]) == "in-place"


def test_rewrite_catches_same_semantics_changed_annotation_bytes(edf_factory, monkeypatch):
    p = edf_factory(edfplus=True)
    put_record(p, 0, b"+0\x14\x14\0+0.50\x14alpha\x14\0")
    original = p.read_bytes()
    doc = AnnotationDoc.load(p)
    sync = storage.sync

    def corrupt(stream):
        stream.seek(0)
        before = stream.read()
        assert b"+0.50" in before
        stream.seek(0)
        # Preserve the numerical value while altering the original encoding.
        stream.write(before.replace(b"+0.50", b"+00.5"))
        sync(stream)

    monkeypatch.setattr(storage, "sync", corrupt)
    with pytest.raises(AnnotationError, match="Verification"):
        doc.save(doc.annotations + [Annotation(D(2), None, "A" * 200)])
    assert p.read_bytes() == original and not list(p.parent.glob("*.part"))


def test_plain_metadata_preserved_and_noop_does_not_convert(edf_factory):
    path = edf_factory(patient=b"CODE 10", recording="Recorder ABC1", reserved="Vendor")
    doc = AnnotationDoc.load(path)
    before = path.read_bytes()
    doc.save([])
    assert path.read_bytes() == before
    assert doc.save([Annotation(D("1"), None, "EVENT")]) == "rewrite"
    after = core.read_header(path)
    assert after.raw[core.PATIENT].rstrip() == b"CODE_10 X X X"
    assert after.raw[core.RECORDING].rstrip() == b"Startdate 05-MAR-2019 X X X Recorder ABC1"
    assert after.raw[core.RESERVED].rstrip() == b"EDF+C Vendor"


@pytest.mark.parametrize("metadata", [{"patient": b"A" * 75}, {"patient": b"\xff"},
                                      {"recording": "R" * 75}, {"reserved": "V" * 44},
                                      {"starttime": "99.99.99"}])
def test_plain_conversion_refuses_loss_without_printing_metadata(edf_factory, metadata):
    path = edf_factory(**metadata)
    before = path.read_bytes()
    with pytest.raises(AnnotationError) as exc:
        AnnotationDoc.load(path).save([Annotation(D("1"), None, "EVENT")])
    assert path.read_bytes() == before and not list(path.parent.glob("*.part"))
    assert "AAA" not in str(exc.value) and "RRR" not in str(exc.value)


def test_markerless_annotation_conversion_preserves_timing(edf_factory):
    path = edf_factory(edfplus=True, reserved="Legacy", n_records=2, recording="Tech")
    put_record(path, 0, b"+0.125\x14\x14\0+0.75\x14early\x14\0")
    put_record(path, 1, b"+1.25\x14later\x14\0")
    doc = AnnotationDoc.load(path)
    assert doc.unreadable_records == 1
    assert doc.save(doc.annotations) == "rewrite"
    assert doc.header.is_edfplus and doc.record_starts == [D(".125"), D("1.125")]
    assert [a.text for a in doc.annotations] == ["early", "later"]


def test_editor_load_respects_exclusive_write_lock(edf_factory):
    p = edf_factory(edfplus=True)
    with storage.source(p, core.read_header(p).revision, writable=True):
        with pytest.raises(OSError):
            AnnotationDoc.load(p)


def test_editor_rejects_writable_alias(edf_factory, tmp_path):
    p = edf_factory(edfplus=True, annotations=[(1, "REMOVE")])
    try:
        os.link(p, tmp_path / "alias.edf")
    except OSError:
        pytest.skip("No file hard links")
    original = p.read_bytes()
    doc = AnnotationDoc.load(p)
    with pytest.raises(OSError):
        doc.save([])
    with pytest.raises(OSError):
        doc.save([Annotation(D(1), None, "A" * 300)])
    assert p.read_bytes() == original


def test_burst_plan_reuses_prior_search_bound(edf_factory):
    p = edf_factory(edfplus=True, n_records=1000, ann_spr=7, spr=1)
    doc = AnnotationDoc.load(p)
    calls = 0

    def check_cancel():
        nonlocal calls
        calls += 1
        return False

    events = [Annotation(D(0), None, "Q")] * 800
    mode, changes = doc.plan(events, should_stop=check_cancel)
    assert mode == "in-place" and len(changes) == 800
    assert calls <= 3200   # includes a cancellation check for each candidate


@pytest.mark.parametrize("bad", [b"1_0", b"1\t", b"1\r", b"1e100", b"-0", b"inf", b"NaN"])
def test_record_duration_rejects_invalid_ascii_syntax(bad):
    with pytest.raises(core.EDFFormatError):
        duration_of(bad)
    assert duration_of(b"1e-2    ") == D("0.01")


def test_high_precision_timing_stays_exact(edf_factory):
    path = edf_factory(edfplus=True, n_records=2)
    fraction = "11223344556677889900112233445566778899"
    for r in range(2):
        put_record(path, r, f"+{r}.{fraction}\x14\x14\x00".encode())
    doc = AnnotationDoc.load(path)
    assert doc.record_starts[1] == D("1." + fraction)
    assert doc.clock(D("0.0000006")) == doc.start + timedelta(microseconds=1)
    assert doc.clock(D("1e40")) is None
    assert Annotation(D("1." + fraction), None, "a").signature() != Annotation(
        D("1." + fraction + "1"), None, "a").signature()
    timeline = Timeline(D(1), False)
    timeline.add(0, D("0." + fraction))
    with pytest.raises(core.EDFFormatError):
        timeline.add(1, D("1." + fraction + "1"))


def test_outsize_or_invalid_new_annotations_never_write(edf_factory):
    p = edf_factory(edfplus=True)
    doc = AnnotationDoc.load(p)
    before = p.read_bytes()
    for a in (Annotation(D(1), None, "X", original_record=-1),
              Annotation(D(1), None, "X", original_record=doc.header.complete_records),
              Annotation(D(1), None, "\ud800"), Annotation(D(1), D("1e-4000"), "X")):
        with pytest.raises(AnnotationError):
            doc.save([a])
    assert p.read_bytes() == before
    with pytest.raises(AnnotationError):
        fmt_seconds(D("0e-99999999"), True)
    put_record(p, 0, b"+0\x14\x14\0+" + b"0" * 65 + b"\x14note\x14\0")
    with pytest.raises(core.EDFFormatError, match="precision"):
        AnnotationDoc.load(p)


@pytest.mark.parametrize("phase", ["load", "plan", "write", "verify"])
def test_cancellation_never_replaces_a_recording(edf_factory, phase):
    p = edf_factory(edfplus=True, n_records=12)
    before = p.read_bytes()
    callbacks = []
    target = 0 if phase == "write" else 12

    def progress(done, total):
        assert total == 24
        callbacks.append(done)

    def should_stop():
        return phase in ("load", "plan") or target in callbacks

    with pytest.raises(CancelledError):
        if phase == "load":
            AnnotationDoc.load(p, should_stop=should_stop)
        else:
            doc = AnnotationDoc.load(p)
            doc.save([Annotation(D("1.125"), None, "X" * 300)], progress=progress,
                     should_stop=should_stop)
    assert p.read_bytes() == before
    assert not list(p.parent.glob("*.part"))


def test_rewrite_checks_projected_disk_space_before_staging(edf_factory, monkeypatch):
    p = edf_factory(edfplus=True)
    before = p.read_bytes()
    monkeypatch.setattr(shutil, "disk_usage", lambda _: SimpleNamespace(free=len(before)))
    monkeypatch.setattr(storage, "temporary_sibling", lambda _: pytest.fail("created staging file"))
    with pytest.raises(AnnotationError, match="Insufficient space"):
        AnnotationDoc.load(p).save([Annotation(D(0), None, "X" * 180)])
    assert p.read_bytes() == before


def test_progress_failure_after_replacement_cannot_change_save_result(edf_factory, monkeypatch):
    p = edf_factory(edfplus=False)
    monkeypatch.setattr(shutil, "disk_usage",
                        lambda _: (_ for _ in ()).throw(OSError("Unsupported")))

    def progress(done, total):
        if done == total:
            raise CancelledError

    doc = AnnotationDoc.load(p)
    assert doc.save([Annotation(D(0), None, "X")], progress=progress) == "rewrite"
    assert doc.annotations == AnnotationDoc.load(p).annotations


def test_rewrite_retains_edited_record_specific_stimulus(edf_factory):
    p = edf_factory(edfplus=True, discontinuous=True, n_records=2)
    put_record(p, 1, b"+100\x14\x14\0+99\x14stimulus\x14\0")
    doc = AnnotationDoc.load(p)
    old = doc.annotations[0]
    updated = Annotation(old.onset, None, "stimulus adjusted", original_record=1)
    assert doc.save([updated]) == "in-place"
    assert doc.annotations[0].original_record == 1
    long = Annotation(old.onset, None, "A" * 120, original_record=1)
    assert doc.save([long]) == "rewrite"
    assert doc.annotations[0].original_record == 1


def test_refuse_tampered_or_stale_edit_reference(edf_factory):
    p = edf_factory(edfplus=True, annotations=[(2, "old")])
    before = p.read_bytes()
    doc = AnnotationDoc.load(p)
    with pytest.raises(AnnotationError, match="duplicate"):
        doc.save(doc.annotations * 2)
    with pytest.raises(AnnotationError, match="outside"):
        doc.save([Annotation(D(-5), None, "new", orig_times=(D(-5), None))])
    assert p.read_bytes() == before


def test_rewrite_detects_waveform_corruption(edf_factory, monkeypatch):
    p = edf_factory(edfplus=True)
    before = p.read_bytes()
    doc = AnnotationDoc.load(p)
    original_sync = storage.sync

    def corrupt(out):
        out.seek(doc.header.header_bytes)
        out.write(bytes([before[doc.header.header_bytes] ^ 1]))
        original_sync(out)

    monkeypatch.setattr(storage, "sync", corrupt)
    with pytest.raises(AnnotationError, match="Signal data changed"):
        doc.save([Annotation(D(0), None, "X" * 200)])
    assert p.read_bytes() == before
    assert not list(p.parent.glob("*.part"))


def test_readback_error_rolls_back_every_attempted_range(edf_factory, monkeypatch):
    p = edf_factory(edfplus=True, annotations=[(0, "ONE"), (3, "TWO")])
    doc = AnnotationDoc.load(p)
    before = p.read_bytes()
    original_sync = storage.sync

    def corrupt_once(stream):
        stream.seek(doc.blocks[3].offset)
        stream.write(b"!")
        original_sync(stream)
        monkeypatch.setattr(storage, "sync", original_sync)

    monkeypatch.setattr(storage, "sync", corrupt_once)
    with pytest.raises(AnnotationError, match="Read-back"):
        doc.save([])
    assert p.read_bytes() == before


def test_unrecoverable_commit_reports_uncertain_original(edf_factory, monkeypatch):
    p = edf_factory(edfplus=True, annotations=[(0, "ONE")])
    doc = AnnotationDoc.load(p)

    def always_fail(stream):
        raise OSError("I/O fault")

    monkeypatch.setattr(storage, "sync", always_fail)
    with pytest.raises(core.WriteFailure, match="Recovery") as exc:
        doc.save([])
    assert exc.value.original_changed


def test_missing_and_overlapping_timing_cannot_be_invented(edf_factory):
    p = edf_factory(edfplus=True, n_records=1)
    put_record(p, 0, b"missing")
    with pytest.raises(core.EDFFormatError, match="infer"):
        AnnotationDoc.load(p)
    p = edf_factory(edfplus=True, n_records=2, discontinuous=True)
    put_record(p, 1, b"+0.72\x14\x14\0")
    with pytest.raises(core.EDFFormatError, match="overlapping"):
        AnnotationDoc.load(p)
