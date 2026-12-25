"""Desktop defaults and recording-independent options across new App frames."""

from datetime import date

from edf_deid import core, gui, preferences
from test_gui import pump, select


def restart(app, monkeypatch):
    """Take the real close path while keeping the session Tk interpreter alive."""
    root = app.root
    with monkeypatch.context() as patch:
        patch.setattr(root, "destroy", app.destroy)
        app.on_close()
    assert not app.winfo_exists()
    root.update()
    return gui.App(root)


def test_first_run_overwrite_requires_explicit_confirmation(app, tmp_path, edf_factory, monkeypatch):
    p = edf_factory(edfplus=True, annotations=[(1, "Event")])
    before = p.read_bytes()
    select(app, tmp_path)
    assert app._gather_options() == core.Options(make_copy=False, neutral_names=False)
    assert "overwrite" in app.l_output.cget("text").lower()

    prompts = []

    def decline(title, text, **kwargs):
        prompts.append((text.lower(), kwargs["default"]))
        return False

    monkeypatch.setattr(gui.messagebox, "askyesno", decline)
    app.b_run.invoke()
    assert len(prompts) == 1 and prompts[0][1] == "no"
    assert "overwrite" in prompts[0][0]
    assert app.worker is None and p.read_bytes() == before

    monkeypatch.setattr(gui.messagebox, "askyesno", lambda title, text, **kw: "overwrite" in text.lower())
    app.b_run.invoke()
    assert pump(app, lambda: app.worker is None and app._last)
    assert app._last[1].ok[0].output == p
    after = p.read_bytes()
    assert after != before and after[176:184] == before[176:184]
    header = core.read_header(p)
    assert after[header.header_bytes:] == before[header.header_bytes:]
    assert core.count_annotations(header) == 1
    assert list(tmp_path.glob("*.edf")) == [p]


def test_restart_restores_options_without_recording_data(app, tmp_path, edf_factory, monkeypatch):
    p = edf_factory("SensitiveName.edf", edfplus=True, annotations=[(1, "SensitiveNote")])
    select(app, tmp_path)
    app.v_subject.set("PrivateCode")
    app.date.set(date(2024, 2, 29))
    for button in (app.k_time, app.k_annot, app.k_sex, app.k_age, app.k_shift,
                   app.k_verify, app.k_recursive, app.k_copy):
        button.invoke()
    app.k_neutral.invoke()  # retain source stems for copies
    assert app.v_copy.get() and not app.v_neutral.get()
    assert pump(app, lambda: app.summary is not None)
    app._use_files([p])
    assert pump(app, lambda: app.summary is not None)
    assert app.k_recursive.instate(["disabled"])

    fresh = restart(app, monkeypatch)
    stored = preferences.settings_path().read_text(encoding="utf-8")
    for private in (p.name, tmp_path.name, "PrivateCode", "SensitiveNote", "MRN12345"):
        assert private not in stored
    assert not fresh.v_folder.get() and not fresh.v_subject.get()
    assert fresh.sel_files is None and fresh.summary is None and fresh._last is None
    assert fresh.b_run.instate(["disabled"])
    assert fresh._gather_options() == core.Options(
        make_copy=True, neutral_names=False, recursive=True, verify_all=True,
        keep_sex=True, keep_age=True, clear_time=True, remove_annotations=True,
        target_date=date(2024, 2, 29), date_mode="shift",
    )


def test_numbered_copies_and_return_to_overwrite_survive_restart(app, tmp_path, edf_factory, monkeypatch):
    p = edf_factory()
    original = p.read_bytes()
    app.k_copy.invoke()
    # Destroy directly before delayed callbacks can run to exercise the final flush.
    app.destroy()
    copies = gui.App(app.root)
    assert copies.k_copy.instate(["selected"])
    assert copies.k_neutral.instate(["selected", "!disabled"])
    select(copies, tmp_path)
    copies.b_run.invoke()
    assert pump(copies, lambda: copies.worker is None and copies._last)
    assert (tmp_path / "recording_000001_deid.edf").is_file()
    assert p.read_bytes() == original

    copies.k_copy.invoke()
    fresh = restart(copies, monkeypatch)
    assert not fresh.v_copy.get() and fresh.k_neutral.instate(["disabled"])
    assert not fresh._gather_options().neutral_names
    fresh.k_copy.invoke()
    assert fresh.k_neutral.instate(["selected", "!disabled"])


def test_invalid_date_preserves_last_valid_choice(app, monkeypatch):
    app.date.set(date(2028, 2, 29))
    app.date.var.set("2028-02-")
    app.k_verify.invoke()
    assert app.date.entry.instate(["invalid"])
    fresh = restart(app, monkeypatch)
    assert fresh.date.get() == date(2028, 2, 29)
    assert fresh.k_verify.instate(["selected"])
    assert fresh.date.entry.instate(["!invalid"])


def test_autosave_reports_failure_and_recovers_without_closing(app, monkeypatch):
    def deny_save(settings):
        raise PermissionError("Profile is read-only")

    with monkeypatch.context() as patch:
        patch.setattr(preferences, "save", deny_save)
        app.k_copy.invoke()
        assert pump(app, lambda: app.l_settings.winfo_manager() == "grid")
        assert app.v_copy.get() and not preferences.settings_path().exists()

    app.k_verify.invoke()
    assert pump(app, lambda: preferences.settings_path().is_file()
                and not app.l_settings.winfo_manager())
    saved = preferences.load()
    assert saved.make_copy and saved.neutral_names and saved.verify_all


def test_invalid_preferences_show_defaults_and_warn(app, monkeypatch):
    path = preferences.settings_path()
    path.write_text('{"version": 1, "make_copy": "false"}', encoding="utf-8")
    fresh = restart(app, monkeypatch)
    assert fresh.l_settings.winfo_manager() == "grid"
    assert not fresh.v_copy.get()
    fresh.k_copy.invoke()
    assert pump(fresh, lambda: not fresh.l_settings.winfo_manager())
    assert preferences.load().make_copy


def test_overwrite_confirmation_identifies_prior_copies(app, tmp_path, edf_factory, monkeypatch):
    p = edf_factory("old_DEID.EDF")
    original = p.read_bytes()
    prompts = []
    monkeypatch.setattr(gui.messagebox, "askyesno",
                        lambda title, message, **kw: prompts.append(message) or False)
    app.k_recursive.invoke()
    select(app, tmp_path)
    app.b_run.invoke()
    assert "Include subfolders" in prompts[0] and "1 file ending in _deid.edf" in prompts[0]
    assert p.read_bytes() == original
