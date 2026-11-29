"""Round-trip through independent EDF libraries: files written by pyedflib
must still open in pyedflib and MNE after de-identification."""

from datetime import date, datetime

import numpy as np
import pytest

from edf_deid.core import Options, run_batch

pyedflib = pytest.importorskip("pyedflib")


def write_with_pyedflib(path, plus=True):
    n_ch, fs, secs = 3, 256, 10
    ftype = pyedflib.FILETYPE_EDFPLUS if plus else pyedflib.FILETYPE_EDF
    w = pyedflib.EdfWriter(str(path), n_ch, file_type=ftype)
    w.setSignalHeaders([{"label": f"TH{i}", "dimension": "uV", "sample_frequency": fs,
                         "physical_max": 500, "physical_min": -500,
                         "digital_max": 32767, "digital_min": -32768}
                        for i in range(n_ch)])
    w.setPatientName("Doe_Jane")
    w.setPatientCode("MRN998877")
    w.setBirthdate(date(1980, 5, 4))
    w.setTechnician("TechBob")
    w.setStartdatetime(datetime(2019, 3, 5, 22, 15, 30))
    rng = np.random.default_rng(0)
    data = [rng.normal(0, 50, fs * secs) for _ in range(n_ch)]
    w.writeSamples(data)
    if plus:
        w.writeAnnotation(2.0, -1, "Jane says hello")
        w.writeAnnotation(5.0, 1.0, "Sleep stage N2")
    w.close()
    return data


@pytest.mark.parametrize("plus", [True, False])
def test_pyedflib_roundtrip(tmp_path, plus):
    p = tmp_path / "rec.edf"
    data = write_with_pyedflib(p, plus)
    res = run_batch(tmp_path, Options(subject_id="SUBJ01",
                                      remove_annotations=True))
    assert len(res.ok) == 1, res.files
    r = pyedflib.EdfReader(str(p))
    try:
        assert r.getStartdatetime() == datetime(2000, 1, 1, 22, 15, 30)
        assert "Doe" not in r.getPatientName()
        assert "MRN" not in r.getPatientCode()
        if plus:
            assert r.getPatientCode() == "SUBJ01"
            assert r.getTechnician() == ""
            assert r.readAnnotations()[0].size == 0
        assert r.getSignalLabels() == ["TH0", "TH1", "TH2"]   # channel names unchanged
        for i in range(3):
            np.testing.assert_allclose(r.readSignal(i), data[i], atol=0.05)
    finally:
        r.close()


def test_mne_reads_result(tmp_path):
    mne = pytest.importorskip("mne")
    p = tmp_path / "rec.edf"
    write_with_pyedflib(p, plus=True)
    run_batch(tmp_path, Options(subject_id="SUBJ01", date_mode="shift",
                                target_date=date(2001, 1, 1)))
    before = mne.io.read_raw_edf(p, preload=True, verbose="error")
    names_before, data_before = list(before.ch_names), before.get_data()
    run_batch(tmp_path, Options(subject_id="SUBJ01", date_mode="shift",
                                target_date=date(2001, 1, 1)))   # second run: idempotent
    raw = mne.io.read_raw_edf(p, preload=True, verbose="error")
    assert raw.ch_names == names_before          # channel names unchanged
    assert (raw.get_data() == data_before).all() # signals unchanged
    assert raw.info["meas_date"].date() == date(2001, 1, 1)
    assert raw.info["subject_info"].get("his_id") == "SUBJ01"
    assert len(raw.annotations) == 2      # kept: option was off
