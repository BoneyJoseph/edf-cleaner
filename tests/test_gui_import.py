"""The GUI module must at least import cleanly (no display needed)."""

import pytest


def test_gui_imports():
    pytest.importorskip("tkinter")
    import edf_deid.gui as gui
    import edf_deid.datepicker  # noqa: F401
    assert gui.APP_NAME == "BNEL EDF Cleaner"


def test_cli_dry_run(tmp_path, capsys):
    from conftest import make_edf
    from edf_deid.cli import main
    p = make_edf(tmp_path / "a.edf", edfplus=True)
    before = p.read_bytes()
    assert main([str(tmp_path), "--dry-run", "-s", "S1"]) == 0
    assert "2000-01-01 22:15:30" in capsys.readouterr().out
    assert p.read_bytes() == before


def test_cli_run(tmp_path):
    from conftest import make_edf
    from edf_deid.cli import main
    p = make_edf(tmp_path / "a.edf")
    assert main([str(tmp_path), "-s", "S1", "-y"]) == 0
    assert p.read_bytes()[8:88].rstrip() == b"S1"
