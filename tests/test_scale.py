"""Wide, fast, fractional and mixed-rate recordings, using synthetic data only."""
import hashlib
import os
from decimal import Decimal as D

import pytest
from hd_fixture import generate

from edf_deid import core, storage
from edf_deid.annotations import Annotation, AnnotationDoc


def signals(path):
    """Check every sample, independently of the application's range iterator."""
    h = core.read_header(path)
    assert h.annotation_signals == [h.ns - 1]
    digest = hashlib.sha256()
    with path.open("rb") as f:
        f.seek(h.header_bytes)
        for _ in range(h.n_records):
            chunk = f.read(sum(h.samples_per_record[:-1]) * 2)
            assert len(chunk) == sum(h.samples_per_record[:-1]) * 2
            digest.update(chunk)
            f.seek(h.samples_per_record[-1] * 2, 1)
        assert f.tell() == path.stat().st_size
    return digest.digest()


@pytest.mark.parametrize("channels,rate,duration", [
    (32, 4000, "0.02"), (128, 4096, "0.125"), (300, 4000, "0.25"),
    (320, 4096, "0.125"), (384, 4096, "1"), (512, 8192, "1"),
])
def test_high_density_roundtrip(tmp_path, channels, rate, duration):
    pyedflib = pytest.importorskip("pyedflib")
    mne = pytest.importorskip("mne")
    path = tmp_path / "synthetic.edf"
    generate(path, channels, rate, 3, duration, stride=1)
    reference = signals(path)
    result = core.run_batch(tmp_path, core.Options(
        make_copy=True, neutral_names=True, remove_annotations=True, verify_all=True))
    assert not result.failed and result.ok[0].annotations_removed == 3
    copy = result.ok[0].output
    assert copy.name == "recording_000001_deid.edf"
    assert core.count_annotations(core.read_header(copy)) == 0
    assert core.count_annotations(core.read_header(path)) == 3
    assert signals(copy) == reference
    doc = AnnotationDoc.load(copy)
    assert doc.save([Annotation(D(duration), None, "SHORT")]) == "in-place"
    assert doc.save(doc.annotations + [Annotation(D(0), None, "X" * 150)]) == "rewrite"
    assert signals(copy) == reference
    with pyedflib.EdfReader(str(copy)) as r:
        assert r.signals_in_file == channels
        assert all(v == rate for v in r.getSampleFrequencies())
        assert r.getNSamples()[-1] == int(3 * D(duration) * rate)
        assert "SHORT" in r.readAnnotations()[2]
    with mne.io.read_raw_edf(copy, preload=False, verbose="error") as raw:
        assert len(raw.ch_names) == channels and raw.info["sfreq"] == rate
        assert len(raw.annotations) == 2


def test_stream_seeks_over_waveform(tmp_path, monkeypatch):
    p = tmp_path / "wide.edf"
    generate(p, 384, 4096, 4)
    reads = []
    original = storage.read_exact

    def track(stream, size):
        reads.append(size)
        return original(stream, size)

    monkeypatch.setattr(storage, "read_exact", track)
    doc = AnnotationDoc.load(p)
    doc.save([Annotation(D(3), None, "END")])
    assert sum(reads) < 512 * 1024  # 12 MiB of waveforms are never requested


def test_mixed_rates_and_two_annotation_channels(tmp_path):
    p = tmp_path / "mixed.edf"
    header, _ = generate(p, 3, 4096, 2)
    hdr = bytearray(p.read_bytes()[:header])
    hdr[272:288] = b"EDF Annotations "
    start = 256 + 216 * 4
    hdr[start:start + 32] = b"4096    60      512     60      "
    with p.open("wb") as f:
        f.write(hdr)
        for i in range(2):
            f.write(b"\x13" * 8192)
            f.write(f"+{i}\x14\x14\0".encode().ljust(120, b"\0"))
            f.write(b"\x09" * 1024)
            f.write(f"+{i}\x14NOTE\x14\0".encode().ljust(120, b"\0"))
    doc = AnnotationDoc.load(p)
    assert len(doc.annotations) == 2
    assert doc.save(doc.annotations + [Annotation(D(0), None, "X" * 200)]) == "rewrite"
    r = core.run_batch(tmp_path, core.Options(remove_annotations=True, verify_all=True))
    assert r.ok[0].annotations_removed == 3
    h = core.read_header(p)
    assert h.samples_per_record[::2] == [4096, 512]
    with p.open("rb") as f:
        for i in range(2):
            f.seek(header + i * h.record_size)
            assert f.read(8192) == b"\x13" * 8192
            f.seek(h.samples_per_record[1] * 2, 1)
            assert f.read(1024) == b"\x09" * 1024
            assert f.read(120) == bytes(120)


def test_rollback_after_short_write(edf_factory, monkeypatch):
    path = edf_factory(edfplus=True, annotations=[(1, "A"), (2, "B")])
    original = path.read_bytes()
    doc = AnnotationDoc.load(path)
    write = storage.write_exact
    calls = []

    def fail_once(f, data):
        calls.append(f.tell())
        if len(calls) == 2:
            f.write(data[:12])
            raise OSError("simulated short write")
        write(f, data)

    monkeypatch.setattr(storage, "write_exact", fail_once)
    with pytest.raises(OSError, match="short write"):
        doc.save([])
    assert path.read_bytes() == original


def test_conflict_during_confirmation(edf_factory):
    path = edf_factory(edfplus=True, annotations=[(1, "OLD")])
    doc = AnnotationDoc.load(path)
    before = path.stat()
    changed = path.read_bytes().replace(b"OLD", b"NEW")

    def confirm(mode):
        path.write_bytes(changed)
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        return True

    with pytest.raises((OSError, ValueError)):
        doc.save([], confirm=confirm)
    assert path.read_bytes() == changed


def test_header_digest_even_when_size_and_time_match(edf_factory):
    path = edf_factory(edfplus=True)
    opts = core.Options()
    items, _ = core.plan([path], opts)
    st = path.stat()
    changed = path.read_bytes().replace(b"EEG C0", b"EEG Z0")
    path.write_bytes(changed)
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
    with pytest.raises(core.WriteFailure):
        core.deidentify_file(items[0], opts)
    assert path.read_bytes() == changed


def test_destination_appears_during_copy(edf_factory, monkeypatch):
    path = edf_factory(edfplus=True)
    output = path.with_name("rec_deid.edf")
    publish = storage.publish_copy

    def race(work, dst):
        dst.write_bytes(b"another output")
        publish(work, dst)

    monkeypatch.setattr(storage, "publish_copy", race)
    result = core.run_batch(path.parent, core.Options(make_copy=True))
    assert result.failed and output.read_bytes() == b"another output"
    assert not list(path.parent.glob("*.part"))


def test_refuse_inconsistent_times(edf_factory):
    p = edf_factory(edfplus=True)
    data = p.read_bytes().replace(b"+3\x14\x14", b"+5\x14\x14")
    p.write_bytes(data)
    with pytest.raises(core.EDFFormatError):
        AnnotationDoc.load(p)
    r = core.run_batch(p.parent, core.Options(remove_annotations=True))
    assert r.failed and p.read_bytes() == data


def test_full_copy_verification_detects_signal_corruption(edf_factory, monkeypatch):
    p = edf_factory(edfplus=True)
    h = core.read_header(p)
    before = p.read_bytes()
    sync = storage.sync

    def corrupt(f):
        f.seek(h.header_bytes)
        storage.write_exact(f, bytes([before[h.header_bytes] ^ 1]))
        sync(f)

    monkeypatch.setattr(storage, "sync", corrupt)
    r = core.run_batch(p.parent, core.Options(make_copy=True, verify_all=True))
    assert r.failed and sorted(p.parent.iterdir()) == [p] and p.read_bytes() == before


def test_cancelled_during_plan_never_writes(edf_factory):
    files = [edf_factory(f"{i}.edf") for i in range(3)]
    original = [p.read_bytes() for p in files]
    calls = iter([False, True])
    result = core.run_batch(files[0].parent, core.Options(), should_stop=lambda: next(calls))
    assert result.cancelled and not result.files
    assert [p.read_bytes() for p in files] == original


def test_confirm_once_or_cancel(edf_factory, monkeypatch):
    path = edf_factory(edfplus=True, annotations=[(1, "OLD")])
    original = path.read_bytes()
    doc = AnnotationDoc.load(path)
    plan = doc.plan
    calls = []

    def count(work):
        calls.append(work)
        return plan(work)

    monkeypatch.setattr(doc, "plan", count)
    assert doc.save([], confirm=lambda mode: False) == "cancelled"
    assert path.read_bytes() == original and len(calls) == 1
    assert doc.save([], confirm=lambda mode: True) == "in-place"
    assert len(calls) == 2


def test_adjacent_high_rate_events_are_distinct(tmp_path):
    from edf_deid.annot_gui import fmt_clock, fmt_elapsed
    p = tmp_path / "high.edf"
    generate(p, 320, 4096, 2, "0.125")
    doc = AnnotationDoc.load(p)
    period = D(1) / 4096
    assert doc.display_digits == 6
    assert fmt_clock(doc, period) == "Day 1  12:34:56.000244"
    assert fmt_elapsed(period * 2, doc.display_digits) == "0:00:00.000488"
    doc.save([Annotation(period, None, "a"), Annotation(2 * period, None, "b")])
    assert [a.onset for a in AnnotationDoc.load(p).annotations] == [period, 2 * period]


def test_active_editor_lock_stops_cleaner(edf_factory):
    p = edf_factory(edfplus=True)
    before = p.read_bytes()
    with storage.source(p, core.read_header(p).revision, writable=True):
        r = core.run_batch(p.parent, core.Options())
        assert r.failed and not r.failed[0].changed
    assert p.read_bytes() == before
    assert core.run_batch(p.parent, core.Options()).ok
