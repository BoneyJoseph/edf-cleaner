"""Failure injection and malformed synthetic files. Never use an existing recording."""
import os

import pytest

from edf_deid import core, storage


def replace_bytes(path, before, after):
    assert len(before) == len(after)
    raw = path.read_bytes()
    assert before in raw
    result = raw.replace(before, after, 1)
    path.write_bytes(result)
    return result


@pytest.mark.parametrize("fault", ["header", "last_block", "sync", "verification"])
def test_rollback_covers_the_failed_range_and_earlier_writes(edf_factory, monkeypatch, fault):
    p = edf_factory(edfplus=True, annotations=[(0, "A"), (4, "B")], signal_reserved="TEST")
    before = p.read_bytes()
    write, sync = storage.write_exact, storage.sync
    attempts = []
    synced = []

    def fail_once(f, data):
        attempts.append(f.tell())
        if len(attempts) == {"header": 1, "last_block": 3}.get(fault):
            f.write(data[:len(data) // 2])
            raise OSError("short write")
        write(f, data)

    def interrupt(f):
        synced.append(True)
        if len(synced) == 1 and fault == "sync":
            raise OSError("disk full")
        sync(f)
        if len(synced) == 1 and fault == "verification":
            f.seek(-120 - core.read_header(p).record_size, 2)
            f.write(b"!")
            sync(f)

    monkeypatch.setattr(storage, "write_exact", fail_once)
    monkeypatch.setattr(storage, "sync", interrupt)
    result = core.run_batch(p.parent, core.Options(remove_annotations=True, verify_all=True))
    assert len(result.failed) == 1 and not result.failed[0].changed
    assert "Restored" in result.failed[0].error
    assert p.read_bytes() == before


def test_persistent_write_failure_flags_original_as_at_risk(edf_factory, monkeypatch):
    p = edf_factory()

    def fail(f, data):
        raise OSError("device error")

    monkeypatch.setattr(storage, "write_exact", fail)
    result = core.run_batch(p.parent, core.Options())
    assert result.failed[0].changed and "Recovery failed" in result.failed[0].error


def test_recovery_limit_never_spills_or_starts_mutation(edf_factory, monkeypatch):
    p = edf_factory(edfplus=True, annotations=[(1, "SENSITIVE")])
    before = p.read_bytes()
    monkeypatch.setattr(core, "MAX_RECOVERY_BYTES", 1)
    opts = core.Options(remove_annotations=True)
    result = core.run_batch(p.parent, opts)
    assert result.failed and not result.failed[0].changed
    assert p.read_bytes() == before and list(p.parent.iterdir()) == [p]
    opts.make_copy = True
    result = core.run_batch(p.parent, opts)
    assert b"SENSITIVE" not in result.ok[0].output.read_bytes()


@pytest.mark.parametrize("during", ["copy", "verify", "scan", "hash"])
def test_cancel_active_long_operation_without_publishing(edf_factory, monkeypatch, during):
    p = edf_factory(edfplus=True, n_records=100, annotations=[(3, "TEST")])
    before = p.read_bytes()
    real = storage.read_exact
    stop = False

    def request_cancel(f, n):
        nonlocal stop
        temporary = isinstance(f.name, (str, bytes)) and str(f.name).endswith(".part")
        if f.tell() >= core.read_header(p).header_bytes and (during == "verify") == temporary:
            stop = True
        return real(f, n)

    monkeypatch.setattr(storage, "read_exact", request_cancel)
    monkeypatch.setattr(core, "CHUNK_BYTES", 256)
    opts = core.Options(make_copy=during in ("copy", "verify"),
                        remove_annotations=during == "scan", verify_all=during != "scan")
    result = core.run_batch(p.parent, opts, should_stop=lambda: stop)
    assert result.cancelled and not result.files
    assert p.read_bytes() == before and list(p.parent.iterdir()) == [p]


def test_callback_cannot_switch_copy_plan_to_overwrite(edf_factory):
    p = edf_factory()
    before = p.read_bytes()
    opts = core.Options(make_copy=True)

    def progress(*args):
        opts.make_copy = False

    result = core.run_batch(p.parent, opts, progress=progress)
    assert result.ok[0].output.name == "rec_deid.edf"
    assert p.read_bytes() == before


@pytest.mark.parametrize("label", [b"EDF annotations ", b"EDF Annotations\x00", b"BDF Annotations "])
def test_mislabeled_second_annotation_channel_is_not_passed_as_eeg(edf_factory, label):
    p = edf_factory(edfplus=True)
    before = replace_bytes(p, b"EEG C1".ljust(16), label)
    result = core.run_batch(p.parent, core.Options(remove_annotations=True))
    assert result.failed and p.read_bytes() == before


def test_malformed_plus_marker_never_collapses_discontinuous_recording(edf_factory):
    p = edf_factory(edfplus=True, reserved="edf+d")
    before = p.read_bytes()
    result = core.run_batch(p.parent, core.Options())
    assert result.failed and p.read_bytes() == before


@pytest.mark.parametrize("duration", [b"1_0", b"1e99", b"-1", b"0", b"NaN"])
def test_bad_duration_is_refused_even_without_scrubbing(edf_factory, duration):
    p = edf_factory()
    raw = bytearray(p.read_bytes())
    raw[core.RECORD_DURATION] = duration.ljust(8)
    p.write_bytes(raw)
    result = core.run_batch(p.parent, core.Options())
    assert result.failed and p.read_bytes() == raw


def test_oversized_annotations_refused_before_body_io(edf_factory, monkeypatch):
    p = edf_factory(edfplus=True)
    monkeypatch.setattr(core, "MAX_ANNOTATION_BYTES", 119)
    with pytest.raises(core.EDFFormatError, match="annotation channel"):
        core.read_header(p).validate_layout()


def test_inconsistent_start_dates_abort_shift(edf_factory):
    p = edf_factory(edfplus=True, recording="Startdate 05-MAR-2018 X X X")
    before = p.read_bytes()
    result = core.run_batch(p.parent, core.Options(date_mode="shift", keep_age=True))
    assert result.aborted and p.read_bytes() == before


def test_multiple_links_allow_copy_but_never_overwrite(edf_factory):
    p = edf_factory()
    before = p.read_bytes()
    alias = p.with_name("raw.backup")
    try:
        os.link(p, alias)
    except OSError:
        pytest.skip("Filesystem does not support hard links")
    result = core.run_batch(p.parent, core.Options())
    assert result.failed and not result.failed[0].changed
    assert core.run_batch(p.parent, core.Options(make_copy=True)).ok
    assert alias.read_bytes() == before


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX FIFO")
def test_special_file_cannot_hang_scan(tmp_path):
    fifo = tmp_path / "pipe.edf"
    os.mkfifo(fifo)
    assert core.scan([fifo]).bad


def test_links_never_followed_in_file_selection(edf_factory):
    p = edf_factory()
    alias = p.with_name("link.edf")
    try:
        alias.symlink_to(p)
        p.with_name("loop").symlink_to(p.parent, target_is_directory=True)
    except OSError:
        pytest.skip("Filesystem does not support symbolic links")
    files = core.find_edf_files(p.parent, core.Options(recursive=True))
    assert set(files) == {p, alias}
    assert core.scan([alias]).bad
    assert core.run_batch(p.parent, core.Options(make_copy=True), files=[alias]).failed


def test_recursive_discovery_reports_unreadable_directory(edf_factory, monkeypatch):
    p = edf_factory()
    before = p.read_bytes()
    restricted = p.with_name("restricted")
    restricted.mkdir()
    scandir = os.scandir

    def denied(directory):
        if directory == restricted:
            raise PermissionError("access denied")
        return scandir(directory)

    monkeypatch.setattr(os, "scandir", denied)
    with pytest.raises(PermissionError):
        core.run_batch(p.parent, core.Options(recursive=True))
    assert p.read_bytes() == before


def test_unrecoverable_waveform_damage_is_not_reported_as_restored(edf_factory, monkeypatch):
    p = edf_factory(edfplus=True, annotations=[(2, "Note")])
    h = core.read_header(p)
    before = p.read_bytes()
    real = storage.sync
    attempts = []

    def corrupt_waveform(f):
        if not attempts:
            f.seek(h.header_bytes)
            f.write(bytes([before[h.header_bytes] ^ 1]))
        attempts.append(True)
        real(f)

    monkeypatch.setattr(storage, "sync", corrupt_waveform)
    result = core.run_batch(p.parent, core.Options(remove_annotations=True, verify_all=True))
    assert result.failed[0].changed and "Recovery failed" in result.failed[0].error
    after = p.read_bytes()
    assert after[:h.header_bytes] == before[:h.header_bytes]
    assert after[h.header_bytes + 1:] == before[h.header_bytes + 1:]


@pytest.mark.parametrize("field,value", [
    (core.N_SIGNALS, b"0000"), (core.N_SIGNALS, b"4097"), (core.N_SIGNALS, b"1_0 "),
    (core.HEADER_BYTES, b"\xff"), (core.N_RECORDS, b"-2"),
    (slice(256, 272), b"EEG\x10"), (slice(688, 696), b"-1"),
    (slice(688, 696), b"0"),
])
def test_unsafe_layout_keeps_source_intact(edf_factory, field, value):
    p = edf_factory()
    before = bytearray(p.read_bytes())
    before[field] = value.ljust(field.stop - field.start)
    p.write_bytes(before)
    assert core.run_batch(p.parent, core.Options()).failed
    assert p.read_bytes() == before


@pytest.mark.parametrize("options", [
    {"date_mode": "foo"}, {"neutral_names": True},
    {"make_copy": True, "copy_suffix": "a?b"},
    {"make_copy": True, "copy_suffix": "_deid\x00"},
    {"make_copy": True, "copy_suffix": " / "},
])
def test_invalid_options_rejected_before_changes(edf_factory, options):
    p = edf_factory()
    before = p.read_bytes()
    with pytest.raises(ValueError):
        core.run_batch(p.parent, core.Options(**options))
    assert p.read_bytes() == before


def test_review_rejects_modified_and_disappeared_inputs(edf_factory):
    p = edf_factory()
    q = edf_factory("q.edf")
    review = core.scan([p, q])
    before = p.read_bytes()
    replace_bytes(q, b"EEG C1", b"EEG Z1")
    assert core.run_batch(p.parent, core.Options(), files=review.files,
                          reviewed=review.revisions).aborted
    q.unlink()
    assert core.run_batch(p.parent, core.Options(), files=review.files,
                          reviewed=review.revisions).aborted
    assert p.read_bytes() == before


def test_plan_consistency_and_cancellation(edf_factory):
    p = edf_factory(edfplus=True, annotations=[(0, "TEST")])
    before = p.read_bytes()
    assert core.output_path_for(p, core.Options()) == p
    assert len(core._annotation_patches(core.read_header(p))) == 1
    assert core.plan([p, p], core.Options())[1]
    with pytest.raises(core.WriteFailure, match="validated"):
        core.deidentify_file(core.PlanItem(p), core.Options())
    plans, _ = core.plan([p], core.Options(make_copy=True))
    with pytest.raises(core.WriteFailure, match="mode"):
        core.deidentify_file(plans[0], core.Options())
    assert core.scan([p], should_stop=lambda: True).valid == 0
    cancelled = iter([False, True])
    result = core.run_batch(p.parent, core.Options(), files=[p], should_stop=lambda: next(cancelled))
    assert result.cancelled and not result.files
    assert before == p.read_bytes()


def test_short_reads_writes_and_header_conflicts(edf_factory):
    from io import BytesIO

    class ShortWriter(BytesIO):
        def write(self, data):
            return super().write(data[:1])

    with pytest.raises(OSError, match="end of file"):
        storage.read_exact(BytesIO(b"x"), 2)
    with pytest.raises(OSError, match="Short write"):
        storage.write_exact(ShortWriter(), b"xx")
    p = edf_factory()
    h = core.read_header(p)
    with storage.open_regular(p) as f:
        with pytest.raises(OSError, match="header changed"):
            h.revision.check(p, f, header_length=h.header_bytes - 1)


def test_keep_age_does_not_depend_on_clock(edf_factory):
    p = edf_factory(edfplus=True, starttime="??", patient="TEST M 04-MAY-1980 TEST")
    assert core.run_batch(p.parent, core.Options(keep_age=True)).ok
    h = core.read_header(p)
    shifted = core._parse_edfplus_date(h.raw[core.PATIENT].decode("ascii").split()[2])
    assert shifted and core.age_on(shifted, h.start.date()) == 38
    assert h.raw[core.STARTTIME] == b"00.00.00"


def test_restored_interruption_propagates(edf_factory, monkeypatch):
    p = edf_factory()
    original = p.read_bytes()
    sync = storage.sync
    interrupted = False

    def interrupt(f):
        nonlocal interrupted
        if not interrupted:
            interrupted = True
            raise KeyboardInterrupt
        sync(f)

    monkeypatch.setattr(storage, "sync", interrupt)
    with pytest.raises(KeyboardInterrupt):
        core.run_batch(p.parent, core.Options())
    assert p.read_bytes() == original


def test_free_space_preflight_sums_destination_volume(edf_factory, monkeypatch):
    from types import SimpleNamespace
    p = edf_factory()
    q = edf_factory("other.edf")
    free = p.stat().st_size + 16
    checks = []

    def capacity(folder):
        checks.append(folder)
        return SimpleNamespace(free=free)

    monkeypatch.setattr(core.shutil, "disk_usage", capacity)
    result = core.run_batch(p.parent, core.Options(make_copy=True))
    assert "Insufficient space" in result.aborted and checks == [p.parent]
    assert set(p.parent.iterdir()) == {p, q}

    def unavailable(folder):
        raise OSError("No capacity data for this share")

    monkeypatch.setattr(core.shutil, "disk_usage", unavailable)
    assert len(core.run_batch(p.parent, core.Options(make_copy=True)).ok) == 2


def test_named_revision_consistent_across_reopens(tmp_path):
    """A file created just now must survive the scan/confirm/open sequence."""
    import os
    from edf_deid import storage
    for n in range(32):
        path = tmp_path / f"new{n}.edf"
        path.write_bytes(b"synthetic recording")
        with storage.open_regular(path) as source:
            held = os.fstat(source.fileno())
            revision = storage.Revision.capture(held, b"synthetic")
            current = storage.Revision.capture(storage.named_stat(path), b"synthetic")
            assert revision == current
            revision.check(path, source, header_length=9)
        revision.check(path)
        with storage.source(path, revision, writable=True) as writer:
            revision.check(path, writer, header_length=9)
