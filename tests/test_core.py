from datetime import date, datetime
from pathlib import Path

import pytest

from edf_deid import core
from edf_deid.core import (EDFFormatError, Options, count_annotations,
                           find_edf_files, read_header, run_batch,
                           validate_subject_id)


def hdr(path: Path) -> bytes:
    return path.read_bytes()[:256]


def field(path: Path, s: slice) -> str:
    return hdr(path)[s].decode("ascii")


def body(path: Path) -> bytes:
    h = read_header(path)
    return path.read_bytes()[h.header_bytes:]


# --- basic header rewrite -------------------------------------------------

def test_plain_edf_fixed_date(edf_factory, tmp_path):
    p = edf_factory()
    before_body = body(p)
    res = run_batch(tmp_path, Options(subject_id="SUBJ01"))
    assert len(res.ok) == 1 and not res.failed
    assert field(p, core.PATIENT) == "SUBJ01".ljust(80)
    assert field(p, core.RECORDING) == " " * 80
    assert field(p, core.STARTDATE) == "01.01.00"
    assert field(p, core.STARTTIME) == "22.15.30"   # time kept by default
    assert body(p) == before_body                   # signal data untouched
    assert len(p.read_bytes()) == 256 * 3 + 6 * 2 * 128 * 2


def test_edfplus_fields_stay_spec_compliant(edf_factory, tmp_path):
    p = edf_factory(edfplus=True)
    run_batch(tmp_path, Options(subject_id="Pt 07", target_date=date(2010, 6, 15)))
    assert field(p, core.PATIENT).rstrip() == "Pt_07 X X X"
    assert field(p, core.RECORDING).rstrip() == "Startdate 15-JUN-2010 X X X"
    assert field(p, core.STARTDATE) == "15.06.10"
    assert field(p, core.RESERVED).startswith("EDF+C")


def test_blank_subject_id_edfplus_uses_X(edf_factory, tmp_path):
    p = edf_factory(edfplus=True)
    run_batch(tmp_path, Options(subject_id=""))
    assert field(p, core.PATIENT).rstrip() == "X X X X"


def test_other_header_fields_unchanged(edf_factory, tmp_path):
    p = edf_factory(edfplus=True)
    before = p.read_bytes()
    run_batch(tmp_path, Options(subject_id="S1"))
    after = p.read_bytes()
    assert before[0:8] == after[0:8]
    assert before[184:] == after[184:]   # everything after start time


def test_clear_time(edf_factory, tmp_path):
    p = edf_factory()
    run_batch(tmp_path, Options(clear_time=True))
    assert field(p, core.STARTTIME) == "00.00.00"


# --- subject ID validation (v1 corrupted files here) ------------------------

@pytest.mark.parametrize("bad", ["Müller", "pté", "x" * 75, "tab\there"])
def test_bad_subject_ids_rejected(bad):
    with pytest.raises(ValueError):
        validate_subject_id(bad)


def test_bad_subject_id_writes_nothing(edf_factory, tmp_path):
    p = edf_factory()
    before = p.read_bytes()
    with pytest.raises(ValueError):
        run_batch(tmp_path, Options(subject_id="Müller"))
    assert p.read_bytes() == before


def test_max_length_subject_id_fits(edf_factory, tmp_path):
    p = edf_factory(edfplus=True)
    sid = "A" * core.MAX_SUBJECT_ID_LEN
    run_batch(tmp_path, Options(subject_id=sid))
    assert field(p, core.PATIENT) == f"{sid} X X X"
    assert field(p, core.RECORDING).startswith("Startdate")


# --- files that are not EDF are never touched ------------------------------

def test_non_edf_file_untouched(tmp_path, edf_factory):
    good = edf_factory("good.edf")
    fake = tmp_path / "fake.edf"
    fake.write_bytes(b"PK\x03\x04 this is a zip" + bytes(300))
    before = fake.read_bytes()
    res = run_batch(tmp_path, Options(subject_id="S"))
    assert fake.read_bytes() == before
    assert [f.source.name for f in res.failed] == ["fake.edf"]
    assert [f.source.name for f in res.ok] == [good.name]


def test_bdf_rejected(tmp_path):
    p = tmp_path / "x.edf"
    p.write_bytes(b"\xffBIOSEMI" + bytes(400))
    with pytest.raises(EDFFormatError, match="BDF"):
        read_header(p)


def test_inconsistent_header_size_rejected(tmp_path, edf_factory):
    p = edf_factory()
    data = bytearray(p.read_bytes())
    data[184:192] = b"999     "
    p.write_bytes(bytes(data))
    with pytest.raises(EDFFormatError):
        read_header(p)


def test_truncated_and_unknown_record_count(edf_factory, tmp_path):
    p = edf_factory(edfplus=True, n_records_field=-1,
                    annotations=[(2, "Spike")])
    data = p.read_bytes()
    p.write_bytes(data[:-100])          # chop off part of the last record
    h = read_header(p)
    assert h.complete_records == 5
    res = run_batch(tmp_path, Options(remove_annotations=True))
    assert len(res.ok) == 1


# --- dates --------------------------------------------------------------

def test_two_digit_year_window():
    assert core.two_digit_year(85) == 1985
    assert core.two_digit_year(99) == 1999
    assert core.two_digit_year(0) == 2000
    assert core.two_digit_year(84) == 2084


def test_edfplus_four_digit_year_wins(edf_factory):
    p = edf_factory(edfplus=True, startdate="05.03.19",
                    recording="Startdate 05-MAR-2019 X X X")
    assert read_header(p).start == datetime(2019, 3, 5, 22, 15, 30)


def test_target_year_out_of_range(edf_factory, tmp_path):
    edf_factory()
    with pytest.raises(ValueError):
        run_batch(tmp_path, Options(target_date=date(2100, 1, 1)))


def test_shift_keeps_intervals(edf_factory, tmp_path):
    a = edf_factory("night1.edf", startdate="05.03.19", starttime="22.15.30")
    b = edf_factory("night3.edf", startdate="07.03.19", starttime="08.00.00")
    res = run_batch(tmp_path, Options(date_mode="shift",
                                      target_date=date(2001, 1, 1)))
    assert len(res.ok) == 2
    assert (field(a, core.STARTDATE), field(a, core.STARTTIME)) == ("01.01.01", "22.15.30")
    assert (field(b, core.STARTDATE), field(b, core.STARTTIME)) == ("03.01.01", "08.00.00")


def test_shift_crosses_month_and_leap_day(edf_factory, tmp_path):
    a = edf_factory("a.edf", startdate="27.02.19")
    b = edf_factory("b.edf", startdate="02.03.19")   # 3 days later
    run_batch(tmp_path, Options(date_mode="shift", target_date=date(2004, 2, 27)))
    assert field(a, core.STARTDATE) == "27.02.04"
    assert field(b, core.STARTDATE) == "01.03.04"    # 2004 has 29 Feb


def test_shift_aborts_on_unreadable_date(edf_factory, tmp_path):
    a = edf_factory("a.edf")
    b = edf_factory("b.edf", startdate="xx.yy.zz")
    before = (a.read_bytes(), b.read_bytes())
    res = run_batch(tmp_path, Options(date_mode="shift"))
    assert res.aborted and "b.edf" in res.aborted
    assert (a.read_bytes(), b.read_bytes()) == before


def test_fixed_mode_repairs_unreadable_date(edf_factory, tmp_path):
    p = edf_factory(startdate="xx.yy.zz", starttime="??")
    res = run_batch(tmp_path, Options())
    assert len(res.ok) == 1
    assert field(p, core.STARTDATE) == "01.01.00"
    assert field(p, core.STARTTIME) == "00.00.00"


# --- annotations -----------------------------------------------------------

ANNS = [(1, "Pt John Doe awake"), (3.5, "Seizure"), (4, "Called Dr Smith")]


def test_annotations_kept_by_default_without_reading_data(edf_factory, tmp_path, monkeypatch):
    """Keeping annotations must not read the data records (speed: header only)."""
    p = edf_factory(edfplus=True, annotations=ANNS)
    monkeypatch.setattr(core, "_annotation_pass",
                        lambda *a, **k: pytest.fail("data records were read"))
    res = run_batch(tmp_path, Options())
    assert res.ok[0].annotation_channel is True
    assert res.ok[0].annotations_removed == 0
    assert b"John Doe" in p.read_bytes()


def test_header_only_io_when_keeping_annotations(edf_factory, tmp_path, monkeypatch):
    """The default path touches only the header: a few requests, whatever the length."""
    import builtins
    p = edf_factory(edfplus=True, n_records=400, annotations=ANNS)
    ops = {"n": 0}
    real_open = builtins.open

    class Counting:
        def __init__(self, f): self._f = f
        def __enter__(self): return self
        def __exit__(self, *a): self._f.close()
        def __getattr__(self, n): return getattr(self._f, n)
        def read(self, *a): ops["n"] += 1; return self._f.read(*a)
        def write(self, *a): ops["n"] += 1; return self._f.write(*a)

    monkeypatch.setattr(core.storage, "open", lambda *a, **k: Counting(real_open(*a, **k)),
                        raising=False)
    run_batch(tmp_path, Options(subject_id="S1"))
    assert 0 < ops["n"] <= 8, ops          # plan read + 1 write + read-back (not 400+)


def test_chunked_pass_matches_record_by_record(edf_factory, tmp_path, monkeypatch):
    """Small chunks force many groups; results must equal one big chunk."""
    p = edf_factory(edfplus=True, n_records=40,
                    annotations=[(i + 0.5, f"Name{i}") for i in range(0, 40, 3)])
    h = read_header(p)
    big = core._annotation_pass(h, scrub=True)
    monkeypatch.setattr(core, "CHUNK_BYTES", h.record_size * 3 + 7)
    small = core._annotation_pass(h, scrub=True)
    assert big == small and big[0] == len(range(0, 40, 3))


def test_annotations_removed_timekeeping_kept(edf_factory, tmp_path):
    p = edf_factory(edfplus=True, annotations=ANNS)
    h0 = read_header(p)
    res = run_batch(tmp_path, Options(remove_annotations=True))
    assert res.ok[0].annotations_removed == 3
    data = p.read_bytes()
    assert b"John" not in data and b"Smith" not in data and b"Seizure" not in data
    assert count_annotations(read_header(p)) == 0
    # every record still starts with its timekeeping stamp
    for r in range(6):
        off = h0.header_bytes + r * h0.record_size + 2 * 2 * 128
        assert data[off:off + 6].startswith(f"+{r}\x14\x14\x00".encode())


def test_remove_annotations_leaves_eeg_samples(edf_factory, tmp_path):
    p = edf_factory(edfplus=True, annotations=ANNS)
    h = read_header(p)
    eeg = lambda d: b"".join(
        d[h.header_bytes + r * h.record_size: h.header_bytes + r * h.record_size + 512]
        for r in range(6))
    before = eeg(p.read_bytes())
    run_batch(tmp_path, Options(remove_annotations=True))
    assert eeg(p.read_bytes()) == before


# --- copy mode / discovery --------------------------------------------------

def test_copy_mode_keeps_original(edf_factory, tmp_path):
    p = edf_factory("rec.edf")
    before = p.read_bytes()
    res = run_batch(tmp_path, Options(subject_id="S", make_copy=True))
    out = tmp_path / "rec_deid.edf"
    assert p.read_bytes() == before
    assert res.ok[0].output == out
    assert field(out, core.PATIENT).rstrip() == "S"
    assert not list(tmp_path.glob("*.part"))
    # second run must not create rec_deid_deid.edf
    run_batch(tmp_path, Options(subject_id="S", make_copy=True))
    assert sorted(x.name for x in tmp_path.iterdir()) == ["rec.edf", "rec_deid.edf"]


def test_recursive_and_extension_case(tmp_path):
    from conftest import make_edf
    (tmp_path / "sub").mkdir()
    make_edf(tmp_path / "A.EDF")
    make_edf(tmp_path / "sub" / "b.edf")
    (tmp_path / "notes.txt").write_text("x")
    assert [p.name for p in find_edf_files(tmp_path, Options())] == ["A.EDF"]
    assert len(find_edf_files(tmp_path, Options(recursive=True))) == 2


def test_idempotent(edf_factory, tmp_path):
    p = edf_factory(edfplus=True, annotations=ANNS)
    opts = Options(subject_id="S1", remove_annotations=True)
    run_batch(tmp_path, opts)
    once = p.read_bytes()
    run_batch(tmp_path, opts)
    assert p.read_bytes() == once


# --- keep sex / age (EDF+) ---------------------------------------------------

def test_keep_sex_and_age(edf_factory, tmp_path):
    # born 04 May 1980, recorded 05 Mar 2019 -> age 38
    p = edf_factory(edfplus=True, patient="MRN1 F 04-MAY-1980 Doe_Jane")
    run_batch(tmp_path, Options(subject_id="S1", keep_sex=True, keep_age=True,
                                target_date=date(2000, 1, 1)))
    code, sex, birth, name = field(p, core.PATIENT).split()
    assert (code, sex, name) == ("S1", "F", "X")
    bd = core._parse_edfplus_date(birth)
    assert bd != date(1980, 5, 4)
    assert core.age_on(bd, date(2000, 1, 1)) == 38


def test_keep_age_hides_90_plus(edf_factory, tmp_path):
    p = edf_factory(edfplus=True, patient="MRN1 M 01-JAN-1925 Old_Man")
    run_batch(tmp_path, Options(keep_sex=True, keep_age=True))
    assert field(p, core.PATIENT).split() == ["X", "M", "X", "X"]


def test_keep_flags_off_by_default(edf_factory, tmp_path):
    p = edf_factory(edfplus=True, patient="MRN1 F 04-MAY-1980 Doe_Jane")
    run_batch(tmp_path, Options(subject_id="S1"))
    assert field(p, core.PATIENT).split() == ["S1", "X", "X", "X"]


def test_keep_flags_ignore_garbage(edf_factory, tmp_path):
    p = edf_factory(edfplus=True, patient="MRN1 female 1980/05/04 Doe")
    run_batch(tmp_path, Options(keep_sex=True, keep_age=True))
    assert field(p, core.PATIENT).split() == ["X", "X", "X", "X"]


def test_keep_flags_ignored_for_plain_edf(edf_factory, tmp_path):
    p = edf_factory(patient="MRN1 F 04-MAY-1980 Doe_Jane")
    run_batch(tmp_path, Options(subject_id="S1", keep_sex=True, keep_age=True))
    assert field(p, core.PATIENT).rstrip() == "S1"


# --- file system dates --------------------------------------------------------

OLD = datetime(2019, 3, 5, 22, 15, 30).timestamp()


def _created(p: Path) -> float:
    st = p.stat()
    return getattr(st, "st_birthtime", st.st_ctime)


@pytest.mark.parametrize("copy", [False, True])
def test_output_gets_deidentification_time(edf_factory, tmp_path, copy):
    import sys
    import time
    p = edf_factory("rec.edf")
    core.stamp_file_times(p, OLD)            # pretend it was recorded in 2019
    assert abs(p.stat().st_mtime - OLD) < 2
    if sys.platform == "win32":
        assert abs(_created(p) - OLD) < 2
    t0 = time.time()
    res = run_batch(tmp_path, Options(make_copy=copy))
    out = res.ok[0].output
    assert not res.ok[0].warnings
    assert out.stat().st_mtime >= t0 - 2
    assert out.stat().st_atime >= t0 - 2
    if sys.platform == "win32":             # creation time only settable on Windows
        assert _created(out) >= t0 - 2
    if copy:                                 # the original keeps its own dates
        assert abs(p.stat().st_mtime - OLD) < 2


def test_malformed_annotation_record_writes_nothing(edf_factory, tmp_path):
    p = edf_factory(edfplus=True, annotations=ANNS)
    h = read_header(p)
    data = bytearray(p.read_bytes())
    off = h.header_bytes + 3 * h.record_size + 2 * 2 * 128
    data[off] = ord("Z")                     # break record 3's timekeeping stamp
    p.write_bytes(bytes(data))
    res = run_batch(tmp_path, Options(subject_id="S1", remove_annotations=True))
    assert res.failed and not res.ok
    assert p.read_bytes() == bytes(data)


# --- scan / cancel --------------------------------------------------------------

def test_scan_summary(edf_factory, tmp_path):
    edf_factory("a.edf", edfplus=True)
    edf_factory("b.edf")
    (tmp_path / "c.edf").write_bytes(b"junk" * 100)
    s = core.scan(find_edf_files(tmp_path, Options()))
    assert (s.edfplus, s.plain, len(s.bad), s.valid) == (1, 1, 1, 2)
    assert s.bad[0][0].name == "c.edf"


def test_cancel_between_files(edf_factory, tmp_path):
    for n in "abcd":
        edf_factory(f"{n}.edf")
    before = (tmp_path / "d.edf").read_bytes()
    done = []
    res = run_batch(tmp_path, Options(subject_id="S"),
                    progress=lambda i, n, name: done.append(i),
                    # The progress hook announces the next file before it is written.
                    should_stop=lambda: (tmp_path / "b.edf").read_bytes()[8:88].rstrip() == b"S")
    assert res.cancelled and res.total == 4
    assert len(res.ok) == 2
    assert (tmp_path / "d.edf").read_bytes() == before


# --- reserved fields / channel definitions -------------------------------------

def _signal_header(p: Path) -> bytes:
    h = read_header(p)
    return p.read_bytes()[256:h.header_bytes]


@pytest.mark.parametrize("marker", ["EDF+C", "EDF+D"])
def test_reserved_cleared_marker_kept(edf_factory, tmp_path, marker):
    p = edf_factory(edfplus=True, reserved=f"{marker} Site:StMary Tech:Bob",
                    signal_reserved="DrSmith note")
    run_batch(tmp_path, Options(subject_id="S1"))
    data = p.read_bytes()
    assert field(p, core.RESERVED) == marker.ljust(44)       # marker exact, rest blank
    assert b"StMary" not in data and b"DrSmith" not in data
    h = read_header(p)
    assert h.is_edfplus
    sig = _signal_header(p)
    assert sig[h.signal_reserved_offset - 256:] == b" " * (32 * h.ns)


def test_plain_edf_reserved_blanked(edf_factory, tmp_path):
    p = edf_factory(reserved="NK export v2 patient room 4")
    run_batch(tmp_path, Options())
    assert field(p, core.RESERVED) == " " * 44
    assert not read_header(p).is_edfplus


def test_channel_definitions_unchanged_byte_for_byte(edf_factory, tmp_path):
    """Labels, transducer, units, ranges, filters and samples per record are
    never touched - only the trailing 32-byte reserved part may change."""
    p = edf_factory(edfplus=True, signal_reserved="vendor note", annotations=ANNS)
    h0 = read_header(p)
    before = _signal_header(p)
    keep = h0.signal_reserved_offset - 256
    run_batch(tmp_path, Options(subject_id="S1", keep_sex=True, keep_age=True,
                                remove_annotations=True))
    after = _signal_header(p)
    assert after[:keep] == before[:keep]
    h1 = read_header(p)
    assert h1.labels == h0.labels == ["EEG C0", "EEG C1", "EDF Annotations"]
    assert h1.samples_per_record == h0.samples_per_record
    assert len(p.read_bytes()) == h0.file_size


def test_discontinuous_timing_survives(edf_factory, tmp_path):
    p = edf_factory(edfplus=True, discontinuous=True, annotations=ANNS)
    run_batch(tmp_path, Options(remove_annotations=True))
    assert field(p, core.RESERVED).startswith("EDF+D")
    h = read_header(p)
    for r in range(6):   # record time stamps still there
        off = h.header_bytes + r * h.record_size + 2 * 2 * 128
        assert p.read_bytes()[off:off + 4].startswith(f"+{r}\x14".encode())


# --- audit fixes --------------------------------------------------------------

def test_annotation_channel_without_edfplus_marker(edf_factory, tmp_path):
    """Some exporters write an 'EDF Annotations' channel but forget 'EDF+C'."""
    p = edf_factory(edfplus=True, reserved="", annotations=[(1, "Jane Doe note")])
    assert not read_header(p).is_edfplus
    s = core.scan([p])
    assert s.annotated == 1
    res = run_batch(tmp_path, Options(remove_annotations=True))
    assert res.ok[0].annotations_found == 1 and res.ok[0].annotations_removed == 1
    assert b"Jane Doe" not in p.read_bytes()


def test_annotation_channel_without_stamps_blanked_when_not_edfplus(edf_factory, tmp_path):
    p = edf_factory(edfplus=True, reserved="", annotations=[(1, "Jane Doe note")])
    h = read_header(p)
    data = bytearray(p.read_bytes())
    off = h.header_bytes + 2 * 2 * 128            # record 0, annotation channel
    data[off] = ord("Z")                           # no valid time stamp
    p.write_bytes(bytes(data))
    res = run_batch(tmp_path, Options(remove_annotations=True))
    assert res.ok and b"Jane Doe" not in p.read_bytes()


def _fail_read_back(monkeypatch):
    orig = core.read_header
    calls = {"n": 0}

    def flaky(path):
        calls["n"] += 1
        if calls["n"] >= 2:                         # 1st = plan, 2nd = read-back
            raise core.EDFFormatError("simulated read-back failure")
        return orig(path)
    monkeypatch.setattr(core, "read_header", flaky)


def test_failure_after_writing_restores_original(edf_factory, tmp_path, monkeypatch):
    p = edf_factory()
    before = p.read_bytes()
    _fail_read_back(monkeypatch)
    res = run_batch(tmp_path, Options(subject_id="S1"))
    f = res.failed[0]
    assert f.changed is False and "read-back" in f.error and "Restored" in f.error
    assert p.read_bytes() == before


def test_failure_in_copy_mode_leaves_original_and_no_copy(edf_factory, tmp_path, monkeypatch):
    p = edf_factory("rec.edf")
    before = p.read_bytes()
    _fail_read_back(monkeypatch)
    res = run_batch(tmp_path, Options(subject_id="S1", make_copy=True))
    assert res.failed[0].changed is False
    assert p.read_bytes() == before
    assert sorted(x.name for x in tmp_path.iterdir()) == ["rec.edf"]   # no bad copy left


def test_failure_before_writing_is_unchanged(edf_factory, tmp_path, monkeypatch):
    p = edf_factory()
    before = p.read_bytes()
    monkeypatch.setattr(core, "new_signal_header",
                        lambda h: (_ for _ in ()).throw(ValueError("boom")))
    res = run_batch(tmp_path, Options())
    assert res.failed[0].changed is False and p.read_bytes() == before


def test_truncated_final_record_annotations_removed(edf_factory, tmp_path):
    p = edf_factory(edfplus=True, n_records=6, annotations=[(5, "Jane Doe late")])
    h = read_header(p)
    data = p.read_bytes()
    # keep record 5 only up to the end of its annotation text (cut the remainder)
    cut = h.header_bytes + 5 * h.record_size + 2 * 2 * 128 + 30
    p.write_bytes(data[:cut])
    assert b"Jane Doe" in p.read_bytes()
    res = run_batch(tmp_path, Options(remove_annotations=True))
    assert res.ok and b"Jane Doe" not in p.read_bytes()
    assert len(p.read_bytes()) == cut               # size unchanged


def test_version_has_single_source():
    from pathlib import Path
    import edf_deid
    toml = (Path(__file__).resolve().parents[1] / "pyproject.toml").read_text()
    assert 'dynamic = ["version"]' in toml and 'attr = "edf_deid.__version__"' in toml
    assert edf_deid.__version__.count(".") == 2
