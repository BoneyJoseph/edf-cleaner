"""Annotation editing: list, delete, edit, add (in place and by rewrite)."""

from decimal import Decimal as D
from pathlib import Path

import pytest

from edf_deid import core
from edf_deid.annotations import (Annotation, AnnotationDoc, AnnotationError,
                                  fmt_seconds)

ANNS = [(1, "Spike detected"), (2.5, "Seizure"), (4, "Spike detected")]


def signal_bytes(p: Path) -> bytes:
    """All non-annotation sample bytes, record by record."""
    h = core.read_header(p)
    data = p.read_bytes()
    out = bytearray()
    for r in range(h.complete_records):
        base = h.header_bytes + r * h.record_size
        pos = 0
        for i, n in enumerate(h.samples_per_record):
            if i not in h.annotation_signals:
                out += data[base + pos: base + pos + 2 * n]
            pos += 2 * n
    return bytes(out)


def texts(doc):
    return sorted((float(a.onset), None if a.duration is None else float(a.duration), a.text)
                  for a in doc.annotations)


def test_format_seconds():
    assert fmt_seconds(D("12.50"), True) == b"+12.5"
    assert fmt_seconds(D("0"), True) == b"+0"
    assert fmt_seconds(D("3.000"), False) == b"3"
    assert fmt_seconds(D("-1.25"), True) == b"-1.25"
    with pytest.raises(AnnotationError):
        fmt_seconds(D("-1"), False)


def test_load_lists_annotations_not_timekeeping(edf_factory):
    p = edf_factory(edfplus=True, annotations=ANNS)
    doc = AnnotationDoc.load(p)
    assert texts(doc) == [(1.0, None, "Spike detected"), (2.5, None, "Seizure"),
                          (4.0, None, "Spike detected")]
    assert doc.in_place_ok and doc.record_starts == [D(r) for r in range(6)]
    assert doc.length == 6


def test_bulk_delete_in_place(edf_factory):
    p = edf_factory(edfplus=True, annotations=ANNS)
    size, sig = p.stat().st_size, signal_bytes(p)
    doc = AnnotationDoc.load(p)
    keep = [a for a in doc.annotations if a.text != "Spike detected"]
    assert doc.save(keep) == "in-place"
    assert texts(AnnotationDoc.load(p)) == [(2.5, None, "Seizure")]
    assert p.stat().st_size == size and signal_bytes(p) == sig
    assert b"Spike" not in p.read_bytes()


def test_edit_text_and_times_in_place(edf_factory):
    p = edf_factory(edfplus=True, annotations=ANNS)
    doc = AnnotationDoc.load(p)
    work = []
    for a in doc.annotations:
        if a.text == "Seizure":   # edited = removed + added again
            a = Annotation(D("2.75"), D("1.5"), "Seizure onset (focal)")
        work.append(a)
    assert doc.save(work) == "in-place"
    assert (2.75, 1.5, "Seizure onset (focal)") in texts(AnnotationDoc.load(p))


def test_add_seizure_in_place_and_read_by_other_tools(edf_factory, tmp_path):
    pyedflib = pytest.importorskip("pyedflib")
    p = edf_factory(edfplus=True, n_records=60, annotations=ANNS)
    sig = signal_bytes(p)
    doc = AnnotationDoc.load(p)
    work = doc.annotations + [Annotation(D("3.2"), D("12.5"), "Seizure — onset left temporal")]
    assert doc.save(work) == "in-place"
    assert signal_bytes(p) == sig
    r = pyedflib.EdfReader(str(p))
    try:
        onsets, durs, descs = r.readAnnotations()
    finally:
        r.close()
    found = [(round(o, 3), round(d, 3), t) for o, d, t in zip(onsets, durs, descs)]
    assert (3.2, 12.5, "Seizure — onset left temporal") in found


def test_rewrite_when_no_space(edf_factory):
    pyedflib = pytest.importorskip("pyedflib")
    # 12 bytes per record: room for the time stamp only
    p = edf_factory(edfplus=True, ann_spr=6, n_records=60, annotations=[])
    sig = signal_bytes(p)
    doc = AnnotationDoc.load(p)
    long = Annotation(D("2"), D("30"), "Seizure: clinical onset, head turn to the right")
    assert doc.plan([long])[0] == "rewrite"
    assert doc.save([long]) == "rewrite"
    h = core.read_header(p)
    assert h.samples_per_record[h.annotation_signals[0]] * 2 >= 60
    assert signal_bytes(p) == sig                       # every sample identical
    assert texts(AnnotationDoc.load(p)) == [(2.0, 30.0, long.text)]
    assert not list(p.parent.glob("*.part"))
    r = pyedflib.EdfReader(str(p))
    try:
        assert list(r.readAnnotations()[2]) == [long.text]
        assert r.getSignalLabels()[:2] == ["EEG C0", "EEG C1"]
    finally:
        r.close()


def test_plain_edf_becomes_edfplus_when_adding(edf_factory):
    pyedflib = pytest.importorskip("pyedflib")
    p = edf_factory(edfplus=False, n_records=60, patient=b"SUBJ01")
    sig = signal_bytes(p)
    doc = AnnotationDoc.load(p)
    assert not doc.in_place_ok and "no annotation channel" in doc.note
    a = Annotation(D("1.5"), D("20"), "Seizure")
    assert doc.save([a]) == "rewrite"
    h = core.read_header(p)
    assert h.is_edfplus and h.labels[-1] == "EDF Annotations"
    assert h.raw[core.PATIENT].decode().split() == ["SUBJ01", "X", "X", "X"]
    assert signal_bytes(p) == sig
    r = pyedflib.EdfReader(str(p))
    try:
        o, d, t = r.readAnnotations()
        assert (round(o[0], 3), round(d[0], 3), t[0]) == (1.5, 20.0, "Seizure")
        assert r.getSignalLabels() == ["EEG C0", "EEG C1"]
    finally:
        r.close()


def test_interrupted_file_keeps_record_times_on_rewrite(edf_factory):
    p = edf_factory(edfplus=True, discontinuous=True, ann_spr=6, annotations=[])
    doc = AnnotationDoc.load(p)
    doc.save([Annotation(D("3"), None, "a fairly long note that needs more room")])
    doc2 = AnnotationDoc.load(p)
    assert doc2.record_starts == [D(r) for r in range(6)]
    assert core.read_header(p).raw[core.RESERVED].startswith(b"EDF+D")


def test_unicode_and_delete_all(edf_factory):
    p = edf_factory(edfplus=True, annotations=ANNS)
    doc = AnnotationDoc.load(p)
    doc.save([Annotation(D("1"), None, "Crise épileptique")])
    assert texts(AnnotationDoc.load(p)) == [(1.0, None, "Crise épileptique")]
    doc = AnnotationDoc.load(p)
    doc.save([])
    assert AnnotationDoc.load(p).annotations == []
    assert all(len(b.tals) == 1 and b.tals[0].timekeeping for b in AnnotationDoc.load(p).blocks)


def test_validation(edf_factory):
    p = edf_factory(edfplus=True, annotations=ANNS)
    doc = AnnotationDoc.load(p)
    before = p.read_bytes()
    for bad in (Annotation(D("-1"), None, "x"), Annotation(D("7"), None, "x"),
                Annotation(D("1"), D("10"), "x"), Annotation(D("1"), None, "")):
        with pytest.raises(AnnotationError):
            doc.save(doc.annotations + [bad])
    assert p.read_bytes() == before


def test_unchanged_annotations_keep_their_bytes(edf_factory):
    p = edf_factory(edfplus=True, annotations=ANNS)
    doc = AnnotationDoc.load(p)
    mode, changed = doc.plan(doc.annotations)
    assert mode == "in-place" and changed == []          # nothing to write
    keep = [a for a in doc.annotations if a.onset != 4]
    mode, changed = doc.plan(keep)
    assert len(changed) == 1 and changed[0].record == 4    # only that record changes


def _ann_block_offset(p, record):
    h = core.read_header(p)
    return h.header_bytes + record * h.record_size + 2 * 2 * 128


def test_unreadable_annotation_data_removed_on_save(edf_factory):
    p = edf_factory(edfplus=True, annotations=ANNS)
    sig = signal_bytes(p)
    data = bytearray(p.read_bytes())
    off = _ann_block_offset(p, 3)
    # time stamp "+3\x14\x14\x00" is 5 bytes; follow it with an entry that never ends
    data[off + 5: off + 120] = b"+3.5\x14" + b"Q" * 110
    p.write_bytes(bytes(data))
    doc = AnnotationDoc.load(p)
    assert doc.in_place_ok and doc.unreadable_records == 1
    assert len(doc.annotations) == 3                     # readable ones still listed
    assert doc.save(doc.annotations) == "in-place"       # saving removes the junk
    after = AnnotationDoc.load(p)
    assert after.unreadable_records == 0 and texts(after) == texts(doc)
    assert b"QQQ" not in p.read_bytes()
    assert after.record_starts[3] == 3                   # time stamp kept
    assert signal_bytes(p) == sig                        # EEG untouched


def test_damaged_time_stamp_rebuilt_in_continuous_file(edf_factory):
    p = edf_factory(edfplus=True, annotations=ANNS)
    sig = signal_bytes(p)
    data = bytearray(p.read_bytes())
    off = _ann_block_offset(p, 2)
    data[off: off + 4] = b"ZZZZ"                          # stamp unreadable
    p.write_bytes(bytes(data))
    doc = AnnotationDoc.load(p)
    assert doc.in_place_ok and doc.unreadable_records == 1
    assert doc.record_starts == [D(r) for r in range(6)]  # rebuilt: record 2 at 2 s
    doc.save(doc.annotations)
    after = AnnotationDoc.load(p)
    assert after.unreadable_records == 0 and after.record_starts[2] == 2
    assert signal_bytes(p) == sig


def test_damaged_time_stamp_in_interrupted_file_is_refused(edf_factory):
    from edf_deid.core import EDFFormatError
    p = edf_factory(edfplus=True, discontinuous=True, annotations=ANNS)
    data = bytearray(p.read_bytes())
    off = _ann_block_offset(p, 2)
    data[off: off + 4] = b"ZZZZ"
    p.write_bytes(bytes(data))
    with pytest.raises(EDFFormatError, match="interrupted"):
        AnnotationDoc.load(p)


def test_in_place_save_reads_no_full_pass_and_updates_in_memory(edf_factory, monkeypatch):
    p = edf_factory(edfplus=True, n_records=60, annotations=ANNS)
    doc = AnnotationDoc.load(p)
    work = [a for a in doc.annotations if a.text != "Seizure"]
    work.append(Annotation(D("30"), D("12"), "Seizure"))
    monkeypatch.setattr(AnnotationDoc, "load",
                        classmethod(lambda cls, path: pytest.fail("whole file re-read")))
    assert doc.save(work) == "in-place"
    monkeypatch.undo()
    fresh = AnnotationDoc.load(p)                      # what is really on disk
    assert texts(doc) == texts(fresh)                  # memory == disk
    assert [b.raw for b in doc.blocks] == [b.raw for b in fresh.blocks]
    # a second save from the same document still works (keys refer to new state)
    work2 = [a for a in doc.annotations if a.text != "Seizure"]
    assert doc.save(work2) == "in-place"
    assert texts(AnnotationDoc.load(p)) == texts(doc)


def test_rewrite_updates_document_in_memory(edf_factory):
    p = edf_factory(edfplus=True, ann_spr=6, n_records=60, annotations=[])
    doc = AnnotationDoc.load(p)
    long = Annotation(D("2"), D("30"), "Seizure: clinical onset, head turn to the right")
    assert doc.save([long]) == "rewrite"
    assert doc.path == p and doc.header.path == p and doc.in_place_ok
    assert texts(doc) == texts(AnnotationDoc.load(p))
    # and the next edit is in place now that there is room
    assert doc.save(doc.annotations + [Annotation(D("40"), None, "Offset")]) == "in-place"
    assert len(AnnotationDoc.load(p).annotations) == 2


# --- second-audit fixes ----------------------------------------------------------

def _put_block(p, rec, raw):
    h = core.read_header(p)
    data = bytearray(p.read_bytes())
    off = h.header_bytes + rec * h.record_size + 2 * 2 * 128
    data[off:off + 120] = raw.ljust(120, b"\x00")
    p.write_bytes(bytes(data))


def test_untouched_unusual_annotations_do_not_block_saving(edf_factory):
    """Recording systems may store an annotation just past the end, or one with
    empty text; deleting something else must still save."""
    p = edf_factory(edfplus=True, n_records=10, annotations=[(5, "Spike")])
    _put_block(p, 9, b"+9\x14\x14\x00+10.4\x14Recording end\x14\x00")
    _put_block(p, 3, b"+3\x14\x14\x00+3.5\x14\x14\x00")
    doc = AnnotationDoc.load(p)
    assert doc.save([a for a in doc.annotations if a.text != "Spike"]) == "in-place"
    after = texts(AnnotationDoc.load(p))
    assert (10.4, None, "Recording end") in after and (3.5, None, "") in after
    assert all(t != "Spike" for _, _, t in after)


def test_editing_text_of_out_of_range_annotation_keeps_its_time(edf_factory):
    p = edf_factory(edfplus=True, n_records=10)
    _put_block(p, 9, b"+9\x14\x14\x00+10.4\x14Recording end Dr Smith\x14\x00")
    doc = AnnotationDoc.load(p)
    old = doc.annotations[0]
    new = Annotation(old.onset, old.duration, "Recording end",
                     orig_times=(old.onset, old.duration))
    doc.save([new])                                   # times unchanged: allowed
    assert texts(AnnotationDoc.load(p)) == [(10.4, None, "Recording end")]
    moved = Annotation(D("12"), None, "x", orig_times=(old.onset, old.duration))
    with pytest.raises(AnnotationError):              # a changed time is checked
        AnnotationDoc.load(p).validate(moved)


def test_rewrite_burst_does_not_bloat_the_file(edf_factory):
    pyedflib = pytest.importorskip("pyedflib")
    p = edf_factory(edfplus=True, n_records=3600, n_data=2, spr=128, ann_spr=6, annotations=[])
    before, sig = p.stat().st_size, signal_bytes(p)
    burst = [Annotation(D(100) + D(i) / 1000, None, "Spike detected") for i in range(400)]
    doc = AnnotationDoc.load(p)
    assert doc.save(burst) == "rewrite"
    assert p.stat().st_size < before * 1.5            # was 20x before the fix
    assert signal_bytes(p) == sig
    assert len(AnnotationDoc.load(p).annotations) == 400
    r = pyedflib.EdfReader(str(p))                    # spilled entries are read normally
    try:
        onsets = sorted(r.readAnnotations()[0])
    finally:
        r.close()
    assert len(onsets) == 400 and abs(onsets[0] - 100) < 1e-6 and abs(onsets[-1] - 100.399) < 1e-6


def test_rewrite_burst_read_by_mne(edf_factory):
    mne = pytest.importorskip("mne")
    p = edf_factory(edfplus=True, n_records=600, n_data=2, spr=128, ann_spr=6, annotations=[])
    burst = [Annotation(D(50) + D(i) / 100, None, f"Spike {i}") for i in range(150)]
    AnnotationDoc.load(p).save(burst)
    raw = mne.io.read_raw_edf(p, preload=False, verbose="error")
    assert len(raw.annotations) == 150
    assert sorted(raw.annotations.onset)[0] == pytest.approx(50.0)
