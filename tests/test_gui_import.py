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


def test_icon_assets_present():
    from pathlib import Path
    from PIL import Image
    import edf_deid
    assets = Path(edf_deid.__file__).parent / "assets"
    with Image.open(assets / "app-icon.ico") as ico:
        assert {(16, 16), (32, 32), (48, 48), (256, 256)} <= ico.ico.sizes()
    for n in (16, 24, 32, 48, 64, 128):
        assert Image.open(assets / f"app-icon-{n}.png").size == (n, n)


def test_theme_assets_present():
    from pathlib import Path
    import edf_deid
    theme = Path(edf_deid.__file__).parent / "assets" / "theme"
    needed = ["button", "accent", "entry", "entry-invalid", "card", "check", "check-on",
              "trough", "bar", "icon-folder", "icon-add", "icon-clean-white", "icon-open",
              "icon-calendar", "icon-alert-amber", "icon-stop"]
    for scale in ("100", "125", "150", "200"):
        for n in needed:
            assert (theme / scale / f"{n}.png").is_file(), (scale, n)


def test_version_info_file(tmp_path):
    import subprocess, sys
    from pathlib import Path
    import edf_deid
    script = Path(__file__).resolve().parents[1] / "packaging" / "version_info.py"
    out = tmp_path / "v.txt"
    subprocess.run([sys.executable, str(script), str(out)], check=True)
    text = out.read_text()
    assert f"'{edf_deid.__version__}'" in text and "BNEL EDF Cleaner" in text
    assert "Copyright" not in text


def test_cli_out_of_range_date_is_a_clean_error(tmp_path, capsys):
    from conftest import make_edf
    from edf_deid.cli import main
    make_edf(tmp_path / "a.edf")
    assert main([str(tmp_path), "-d", "2100-01-01", "-n"]) == 2
    assert "between 1985 and 2084" in capsys.readouterr().err
