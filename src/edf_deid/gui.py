"""BNEL EDF Cleaner desktop window."""

from __future__ import annotations

import os
import queue
import subprocess
import sys
import threading
from concurrent.futures import CancelledError
import tkinter as tk
from datetime import date
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from . import APP_NAME, CREDIT, __version__, preferences
from .core import (
    EDF_EXTENSIONS,
    MAX_SUBJECT_ID_LEN,
    MAX_YEAR,
    MIN_YEAR,
    BatchResult,
    Options,
    ScanSummary,
    find_edf_files,
    run_batch,
    scan,
    validate_subject_id,
)
from .datepicker import DatePicker
from .theme import Theme
from .review import FileReview, size_label
from .widgets import ResearchBanner, Spinner, Tooltip

try:  # drag and drop is optional: the app works without it
    from tkinterdnd2 import DND_FILES, TkinterDnD
except Exception:  # pragma: no cover
    DND_FILES = TkinterDnD = None

ASSETS = Path(__file__).resolve().parent / "assets"
DEFAULT_DATE = preferences.Preferences().target_date
SUBJECT_HINT = f"Optional · Up to {MAX_SUBJECT_ID_LEN} printable ASCII characters"
DATE_HINT = "Apply this date to all selected recordings."


def _plural(n: int, word: str, plural: str | None = None) -> str:
    return f"{n:,} {word if n == 1 else (plural or word + 's')}"


def _enable_hidpi() -> None:
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass


def _set_icon(root: tk.Tk) -> None:
    """Window + taskbar icon (the exe itself gets the .ico from PyInstaller)."""
    try:
        if sys.platform == "win32":
            import ctypes  # own taskbar group/icon instead of python.exe's
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("BNEL.EDFCleaner")
            root.iconbitmap(default=str(ASSETS / "app-icon.ico"))
        else:
            imgs = [tk.PhotoImage(master=root, file=str(ASSETS / f"app-icon-{n}.png"))
                    for n in (16, 32, 64)]
            root.iconphoto(True, *imgs)
            root._icon_refs = imgs
    except Exception:
        pass   # an icon problem must never stop the app


def _open_in_explorer(path: Path) -> None:
    try:
        path = path.absolute()
        if not path.is_dir():
            raise OSError("The recording folder is unavailable.")
        if sys.platform == "win32":
            os.startfile(str(path))  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(path)])
        else:
            subprocess.Popen(["xdg-open", str(path)])
    except (OSError, ValueError) as exc:
        messagebox.showerror(APP_NAME, f"Could not open the folder.\n\n{exc}")


class App(ttk.Frame):
    def __init__(self, root: tk.Tk):
        self.theme = Theme(root)
        u = self.theme.u
        super().__init__(root, padding=(u(12), u(10), u(12), u(4)))
        self.root = root
        self._selection_dir: Path | None = None

        self.queue: queue.Queue = queue.Queue()
        self.worker: threading.Thread | None = None
        self.stop_event = threading.Event()
        self.scan_token = 0
        self.summary: ScanSummary | None = None
        self.sel_files: list[Path] | None = None     # None = folder mode
        self._setting_path = False
        self._scan_job = None
        self._scan_running = False
        self._polling = False
        self._poll_job = self._open_job = self._drop_job = None
        self._last: tuple[ScanSummary, BatchResult] | None = None
        self._active_summary = None
        self._scanner: threading.Thread | None = None
        self._stop_open = threading.Event()
        self._stop_scan = threading.Event()
        self.last_output_dir: Path | None = None
        self.editor = None          # open annotation editor, if any
        self._opening = False       # editor file being read in the background

        self._preference_job = None
        self._preferences_dirty = False
        try:
            self._saved = preferences.load()
        except (OSError, ValueError, RuntimeError):
            self._saved = None
        self._current = self._saved or preferences.Preferences()
        self.v_folder = tk.StringVar()
        self.v_subject = tk.StringVar()
        self.v_recursive = tk.BooleanVar(value=self._current.recursive)
        self.v_copy = tk.BooleanVar(value=self._current.make_copy)
        self.v_verify = tk.BooleanVar(value=self._current.verify_all)
        self.v_neutral = tk.BooleanVar(value=self._current.neutral_names)
        self.v_time = tk.BooleanVar(value=self._current.clear_time)
        self.v_shift = tk.BooleanVar(value=self._current.shift)
        self.v_annot = tk.BooleanVar(value=self._current.remove_annotations)
        self.v_sex = tk.BooleanVar(value=self._current.keep_sex)
        self.v_age = tk.BooleanVar(value=self._current.keep_age)

        self._build()
        self.grid(sticky="nsew")
        root.columnconfigure(0, weight=1)
        root.rowconfigure(0, weight=1)

        self.v_folder.trace_add("write", lambda *_: self._path_edited())
        self.v_recursive.trace_add("write", lambda *_: self._schedule_scan())
        self.v_copy.trace_add("write", lambda *_: self._schedule_scan())
        self.v_subject.trace_add("write", lambda *_: self._check_subject())
        self.v_shift.trace_add("write", lambda *_: self._check_date())
        self.v_neutral.trace_add("write", lambda *_: self._refresh())
        for variable in (self.v_recursive, self.v_copy, self.v_verify, self.v_neutral,
                         self.v_time, self.v_shift, self.v_annot, self.v_sex, self.v_age,
                         self.date.var):
            variable.trace_add("write", self._preferences_changed)
        self._enable_drop()
        self.bind("<Destroy>", self._on_destroy, add="+")
        if self._saved is None:
            self._settings_warning("Could not load settings. Check the defaults before cleaning.")
        self._check_date()
        self._start_scan()          # shows the drop hint straight away

    def _settings_warning(self, text: str) -> None:
        self.l_settings.configure(text=text)
        self.l_settings.grid()

    def _preferences_changed(self, *_):
        # Record the controls themselves. Batch options mask recursion for
        # explicit files and numbering when overwriting originals.
        try:
            target = self.date.get()
        except ValueError:
            target = self._current.target_date  # date still being typed
        self._current = preferences.Preferences(
            make_copy=self.v_copy.get(), neutral_names=self.v_neutral.get(),
            verify_all=self.v_verify.get(), recursive=self.v_recursive.get(),
            shift=self.v_shift.get(), clear_time=self.v_time.get(),
            remove_annotations=self.v_annot.get(), keep_sex=self.v_sex.get(),
            keep_age=self.v_age.get(), target_date=target)
        if self._preference_job:
            self.after_cancel(self._preference_job)
        self._preferences_dirty = True
        self._preference_job = self.after(250, self._save_preferences)

    def _save_preferences(self, closing=False):
        self._preference_job = None
        try:
            if self._current != self._saved:
                preferences.save(self._current)
        except (OSError, ValueError, RuntimeError):
            if not closing:
                self._settings_warning("Could not save settings. Changes apply to this session only.")
        else:
            self._saved = self._current
            self._preferences_dirty = False
            if not closing:
                self.l_settings.grid_remove()

    def _on_destroy(self, event) -> None:
        """Cancel pending timers when the window closes (no stray callbacks)."""
        if event.widget is self:
            self.scan_token += 1
            self._stop_open.set()
            self._stop_scan.set()
            if self._preference_job:
                self.after_cancel(self._preference_job)
            if self._preferences_dirty:
                self._save_preferences(closing=True)
            for job in (self._scan_job, self._open_job, self._poll_job, self._drop_job):
                if job:
                    self.after_cancel(job)

    # ======================================================================
    # layout
    # ======================================================================
    def _card(self, row: int, pady=(0, 0)) -> ttk.Frame:
        u = self.theme.u
        card = ttk.Frame(self, style="Card.TFrame", padding=(u(14), u(12), u(14), u(12)))
        card.grid(row=row, column=0, sticky="ew", pady=pady)
        return card

    def _build(self) -> None:
        t, u = self.theme, self.theme.u
        self.columnconfigure(0, weight=1, minsize=u(802))

        def icon(kind, normal=""):
            return (t.icon(kind, normal), "disabled", t.icon(kind, "muted"))

        head = ttk.Frame(self)
        head.grid(row=0, column=0, sticky="ew", pady=(0, u(12)))
        head.columnconfigure(1, weight=1)
        title = ttk.Frame(head)
        title.grid(row=0, column=0, sticky="w")
        size = min((32, 48, 64), key=lambda n: abs(n - 38 * t.factor))
        try:
            self._title_icon = tk.PhotoImage(master=self.root, file=str(ASSETS / f"app-icon-{size}.png"))
            ttk.Label(title, image=self._title_icon).grid(row=0, column=0, padx=(0, u(10)))
        except tk.TclError:
            pass
        ttk.Label(title, text=APP_NAME, style="Title.TLabel").grid(row=0, column=1)
        ttk.Label(title, text=__version__, style="Status.TLabel").grid(
            row=0, column=2, padx=(u(8), 0), pady=(u(4), 0))
        self.banner = ResearchBanner(head, scale=t.factor)
        self.banner.grid(row=0, column=2, sticky="e")
        head.bind("<Configure>", lambda e: self.banner.fit(
            e.width - title.winfo_reqwidth() - u(16)))

        c = self._card(1)
        c.columnconfigure(0, weight=1)
        top = ttk.Frame(c, style="Inner.TFrame")
        top.grid(row=0, column=0, columnspan=3, sticky="ew", pady=(0, u(8)))
        top.columnconfigure(1, weight=1)
        ttk.Label(top, text="Recordings", style="CardHeading.TLabel").grid(row=0, column=0)
        self.l_summary = ttk.Label(top, style="Summary.TLabel")
        self.l_summary.grid(row=0, column=1, sticky="w", padx=u(12))
        self.b_alert = ttk.Button(top, image=t.icon("alert-amber"), compound="left",
                                  style="Chip.TButton", command=self._show_bad)
        self.b_alert.grid(row=0, column=2, padx=(0, u(8)))
        self.b_alert.grid_remove()
        Tooltip(self.b_alert, self._bad_tooltip)
        self.b_review = ttk.Button(top, text="Review files", style="Small.TButton",
                                   command=self._review)
        self.b_review.grid(row=0, column=3, padx=(0, u(6)))
        self.b_clear = ttk.Button(top, text="Clear", style="Small.TButton", command=self._clear)
        self.b_clear.grid(row=0, column=4)
        Tooltip(self.b_clear, "Clear the selection. No files are deleted.")
        self.e_folder = ttk.Entry(c, textvariable=self.v_folder, width=1)
        self.e_folder.grid(row=1, column=0, sticky="ew")
        self.e_folder.bind("<Return>", lambda e: self._start_scan())
        self.b_folder = ttk.Button(c, text="Choose folder", image=icon("folder"),
                                   compound="left", command=self._browse_folder, style="Card.TButton")
        self.b_files = ttk.Button(c, text="Add files", image=icon("add"), compound="left",
                                  command=self._browse_files, style="Card.TButton")
        for col, button in enumerate((self.b_folder, self.b_files), 1):
            button.grid(row=1, column=col, padx=(u(8), 0))
        low = ttk.Frame(c, style="Inner.TFrame")
        low.grid(row=2, column=0, columnspan=3, sticky="ew", pady=(u(6), 0))
        low.columnconfigure(0, weight=1)
        self.l_source = ttk.Label(low, style="CardHint.TLabel", width=1)
        self.l_source.grid(row=0, column=0, sticky="ew")
        Tooltip(self.l_source, lambda: self.l_source.cget("text"))
        self.k_recursive = ttk.Checkbutton(low, text="Include subfolders", variable=self.v_recursive)
        self.k_recursive.grid(row=0, column=1, sticky="e")

        c = self._card(2, pady=(u(10), 0))
        c.columnconfigure(0, weight=1, uniform="fields")
        c.columnconfigure(1, weight=1, uniform="fields")
        for col, label in enumerate(("Subject ID", "Recording date")):
            ttk.Label(c, text=label, style="CardHeading.TLabel").grid(
                row=0, column=col, sticky="w", pady=(0, u(7)))
        self.e_subject = ttk.Entry(c, textvariable=self.v_subject, width=1)
        self.e_subject.grid(row=1, column=0, sticky="ew", padx=(0, u(18)))
        self.l_subject = ttk.Label(c, text=SUBJECT_HINT, style="CardHint.TLabel",
                                   wraplength=u(350), justify="left")
        self.l_subject.grid(row=2, column=0, sticky="nw", pady=(u(5), 0))
        dates = ttk.Frame(c, style="Inner.TFrame")
        dates.grid(row=1, column=1, sticky="w")
        self.date = DatePicker(dates, self._current.target_date, MIN_YEAR, MAX_YEAR,
                               on_change=self._check_date, icon=t.icon("calendar"))
        self.date.grid(row=0, column=0)
        Tooltip(self.date.button, "Pick a date (Alt+Down)")
        self.k_shift = ttk.Checkbutton(dates, text="Keep date intervals", variable=self.v_shift)
        self.k_shift.grid(row=0, column=1, padx=(u(14), 0))
        Tooltip(self.k_shift, "Shift the earliest recording to this date. Keep the number of days between recordings.")
        self.l_date = ttk.Label(c, text=DATE_HINT, style="CardHint.TLabel",
                                wraplength=u(365), justify="left")
        self.l_date.grid(row=2, column=1, sticky="nw", pady=(u(5), 0))
        ttk.Separator(c).grid(row=3, column=0, columnspan=2, sticky="ew", pady=u(12))
        options = ttk.Frame(c, style="Inner.TFrame")
        options.grid(row=4, column=0, columnspan=2, sticky="ew")
        self.k_sex = ttk.Checkbutton(options, variable=self.v_sex, text="Keep sex")
        self.k_age = ttk.Checkbutton(options, variable=self.v_age, text="Keep age at recording")
        self.k_annot = ttk.Checkbutton(options, variable=self.v_annot, text="Remove annotations")
        self.k_time = ttk.Checkbutton(options, variable=self.v_time, text="Set time to midnight")
        for i, w in enumerate((self.k_time, self.k_annot, self.k_sex, self.k_age)):
            options.columnconfigure(i, weight=1)
            w.grid(row=0, column=i, sticky="w")
        Tooltip(self.k_time, "Replace each start time with 00:00:00. Relative event times stay unchanged.")
        Tooltip(self.k_sex, "Keep the sex field in EDF+ recordings where available.")
        Tooltip(self.k_age, "Shift the EDF+ birthdate to preserve age in days. Ages 90 and over and unchanged birthdates are removed.")
        Tooltip(self.k_annot, "Remove event text and retain record timing. Leave unchecked to keep events.")

        c = self._card(3, pady=(u(10), 0))
        c.columnconfigure(2, weight=1)
        ttk.Label(c, text="Output", style="CardHeading.TLabel").grid(row=0, column=0, sticky="w")
        self.l_output = ttk.Label(c, style="CardMuted.TLabel")
        self.l_output.grid(row=0, column=1, columnspan=2, sticky="w", padx=u(12))
        self.k_copy = ttk.Checkbutton(c, variable=self.v_copy, text="Create copies")
        self.k_neutral = ttk.Checkbutton(c, variable=self.v_neutral, text="Use numbered names")
        self.k_verify = ttk.Checkbutton(c, variable=self.v_verify, text="Verify all samples")
        for i, w in enumerate((self.k_copy, self.k_neutral, self.k_verify)):
            w.grid(row=1, column=i, sticky="w", padx=(0, u(26)), pady=(u(8), 0))
        self.l_settings = ttk.Label(c, style="CardError.TLabel")
        self.l_settings.grid(row=2, column=0, columnspan=3, sticky="w", pady=(u(5), 0))
        self.l_settings.grid_remove()
        Tooltip(self.k_copy, "Create separate files instead of overwriting originals. This choice is remembered.")
        Tooltip(self.k_neutral, "Name copies recording_000001_deid.edf and so on, without source names.")
        Tooltip(self.k_verify, "Read every waveform byte to compare SHA-256 digests. This takes longer.")

        cmd = self._cmd = ttk.Frame(self)
        cmd.grid(row=4, column=0, sticky="ew", pady=(u(12), 0))
        cmd.columnconfigure(4, weight=1)
        self.b_open = ttk.Button(cmd, text="Open folder", image=icon("open"),
                                 compound="left", command=self._open_folder)
        self.b_annot = ttk.Button(cmd, text="Annotations…", image=icon("notes"),
                                  compound="left", command=self._open_annotations)
        self.b_results = ttk.Button(cmd, text="Last results", command=self._results)
        for i, b in enumerate((self.b_open, self.b_annot, self.b_results)):
            b.grid(row=0, column=i, padx=(0, u(8)))
        Tooltip(self.b_annot, "Review or edit annotations in one recording. Saving edits changes that file directly.")
        self.b_run = ttk.Button(cmd, text="Clean", image=icon("clean", "white"),
                                compound="left", style="Accent.TButton", command=self._start)
        self.b_run.grid(row=0, column=5, sticky="e")
        Tooltip(self.b_run, lambda: "Close the annotation window to clean files."
                if self.editor is not None and self.editor.winfo_exists() else "")
        self.spinner = Spinner(cmd, size=u(18))
        self.b_cancel = ttk.Button(cmd, text="Cancel", image=icon("stop"),
                                   compound="left", command=self._cancel)
        self.progress = ttk.Progressbar(self, mode="determinate")
        foot = ttk.Frame(self)
        foot.grid(row=6, column=0, sticky="ew", pady=(u(10), u(4)))
        foot.columnconfigure(0, weight=1)
        self.l_status = ttk.Label(foot, text="Ready", style="Status.TLabel", width=1)
        self.l_status.grid(row=0, column=0, sticky="ew")
        Tooltip(self.l_status, lambda: self.l_status.cget("text"))
        ttk.Label(foot, text=CREDIT, style="Credit.TLabel").grid(
            row=0, column=1, sticky="e", padx=(u(16), 0))

        self._inputs = [self.e_folder, self.k_recursive, self.e_subject, self.date,
                        self.k_copy, self.k_neutral, self.k_verify, self.k_sex, self.k_age,
                        self.k_annot, self.k_time, self.k_shift, self.b_review, self.b_clear,
                        self.b_folder, self.b_files, self.b_open, self.b_annot, self.b_results]

    def _set_path_text(self, text: str) -> None:
        self._setting_path = True
        try:
            self.v_folder.set(text)
        finally:
            self._setting_path = False
        self._schedule_scan()

    def _path_edited(self) -> None:
        if not self._setting_path:
            self.sel_files = None
            self._schedule_scan()

    def _clear(self):
        if self.worker is not None:
            return
        self.sel_files = None
        self.last_output_dir = self._last = self._selection_dir = None
        self._set_path_text("")
        self.e_folder.focus_set()
        if not self._opening:
            self.l_status.configure(text="Ready")

    def _review(self):
        if self.summary and self.summary.files and not self.worker:
            FileReview(self, self.summary)

    def _results(self):
        if self._last and not self.worker:
            FileReview(self, *self._last)

    def _browse_folder(self) -> None:
        folder = filedialog.askdirectory(parent=self.root, title="Folder with EDF files", mustexist=True)
        if folder:
            self.sel_files = None
            self._set_path_text(str(Path(folder)))

    def _browse_files(self) -> None:
        names = filedialog.askopenfilenames(
            parent=self.root, title="Select EDF recordings",
            filetypes=[("EDF files", "*.edf *.EDF")])
        if names:
            selection = self.sel_files or (self.summary.files if self.summary else ())
            self._use_files([*selection, *(Path(n) for n in names)])

    def _use_files(self, files: list[Path]) -> None:
        if self.worker:
            return
        if not files:
            self._clear()
            return
        if any(p.suffix.lower() not in EDF_EXTENSIONS for p in files):
            messagebox.showerror(APP_NAME, "Select only .edf recordings.", parent=self.root)
            return
        self.sel_files = sorted(set(files))
        parents = {p.parent for p in self.sel_files}
        self._selection_dir = self.sel_files[0].parent if len(parents) == 1 else None
        label = str(self.sel_files[0]) if len(self.sel_files) == 1 else (
            f"{len(self.sel_files):,} files in {next(iter(parents))}" if len(parents) == 1 else
            f"{len(self.sel_files):,} files across {len(parents):,} folders")
        self._set_path_text(label)

    def _enable_drop(self) -> None:
        self.dnd = False
        if TkinterDnD is None:
            return
        try:
            TkinterDnD._require(self.root)
        except Exception:
            return
        def register(w):
            try:
                w.drop_target_register(DND_FILES)
                w.dnd_bind("<<Drop>>", self._on_drop)
                self.dnd = True
            except Exception:
                pass
            for child in w.winfo_children():
                register(child)
        register(self.root)

    def _on_drop(self, event):
        # This operation never takes ownership. Do not tell Explorer to move
        # or delete anything, including on rejected drops.
        if self.worker or self.grab_current() is not None:
            return "refuse_drop"
        try:
            paths = [Path(p) for p in self.root.tk.splitlist(event.data) if p]
        except (ValueError, tk.TclError):
            return "refuse_drop"
        if paths and all(p.suffix.lower() in EDF_EXTENSIONS for p in paths):
            self._use_files(paths)
        elif len(paths) == 1:
            # A dropped network folder may take seconds to resolve. Never
            # block Tk, or replace the existing selection for a rejected file.
            pending, selection = queue.Queue(), (self.v_folder.get(), self.sel_files)
            path = paths[0]

            def classify():
                try:
                    pending.put(path.is_dir())
                except (OSError, ValueError):
                    pending.put(False)

            def finish_drop():
                self._drop_job = None
                if selection != (self.v_folder.get(), self.sel_files) or self.worker:
                    return
                try:
                    folder = pending.get_nowait()
                except queue.Empty:
                    self._drop_job = self.after(50, finish_drop)
                    return
                if folder:
                    self.sel_files = None
                    self._set_path_text(str(path))
                else:
                    self.l_status.configure(text="Drop one folder or a group of EDF files.")

            if self._drop_job:
                self.after_cancel(self._drop_job)
            threading.Thread(target=classify, daemon=True).start()
            self._drop_job = self.after(10, finish_drop)
        else:
            self.l_status.configure(text="Drop one folder or a group of EDF files.")
            return "refuse_drop"
        return "copy"

    # ======================================================================
    # background scan of the selection (headers only)
    # ======================================================================
    def _schedule_scan(self) -> None:
        # Invalidate synchronously, including during the debounce interval.
        self._stop_scan.set()
        self.scan_token += 1
        self.summary = None
        self._scan_running = False
        self._scan_message("Checking selection…")
        if self._scan_job:
            self.after_cancel(self._scan_job)
        self._scan_job = self.after(250, self._start_scan)

    def _start_scan(self) -> None:
        if self._scan_job:
            self.after_cancel(self._scan_job)
            self._scan_job = None
        if self.worker:
            return
        try:
            if not self.winfo_exists():
                return
        except tk.TclError:
            return
        self._stop_scan.set()
        self.scan_token += 1
        token = self.scan_token
        self.summary = None
        self._scan_running = False
        folder = self.v_folder.get().strip()
        if self.sel_files is None and not folder:
            self._scan_message("Drop a folder or EDF files here, or choose them above."
                               if self.dnd else "Choose a folder or select individual EDF files.")
            return
        # Keep at most one filesystem walk alive. On a slow network share
        # the OS may take a while to return from an outstanding read.
        if self._scanner is not None and self._scanner.is_alive():
            self._scan_job = self.after(75, self._start_scan)
            return
        self._scan_message("Checking files…")
        opts = self._gather_options()
        files = tuple(self.sel_files) if self.sel_files is not None else None

        self._stop_scan = threading.Event()
        stale, messages = self._stop_scan.is_set, self.queue

        def work():

            try:
                if stale():
                    return
                if files is not None:
                    found = list(files)
                elif Path(folder).suffix.lower() in EDF_EXTENSIONS and not Path(folder).is_dir():
                    found = [Path(folder)]
                else:
                    found = find_edf_files(folder, opts, should_stop=stale)
                summary = scan(found, should_stop=stale)
                if not stale():
                    messages.put(("scan", token, summary, None))
            except Exception as e:
                if not stale():
                    messages.put(("scan", token, None, str(e) or type(e).__name__))
        self._scan_running = True
        try:
            self._scanner = threading.Thread(target=work, daemon=True)
            self._scanner.start()
        except RuntimeError as exc:
            messages.put(("scan", token, None, str(exc)))
        self._ensure_polling()

    def _ensure_polling(self) -> None:
        """One poll loop at a time; it runs while a scan or a clean is active."""
        if not self._polling:
            self._polling = True
            self._poll_job = self.after(40, self._poll)

    def _scan_message(self, text: str, error: bool = False) -> None:
        self._note(self.l_source, text, error)
        self.l_summary.configure(text="")
        self.b_alert.grid_remove()
        self._refresh()

    def _scan_done(self, summary: ScanSummary | None, error: str | None) -> None:
        if error or summary is None:
            self._scan_message(error or "Could not read the folder", error=True)
            return
        self.summary = summary
        n = len(summary.files)
        if not n:
            message = "No EDF files found"
            if self.v_copy.get():
                message += " · Existing _deid copies are excluded"
            self._scan_message(message, error=True)
            return
        kinds = []
        if summary.edfplus:
            kinds.append(f"{summary.edfplus:,} EDF+")
        if summary.plain:
            kinds.append(f"{summary.plain:,} EDF")
        self.l_summary.configure(text=" · ".join(kinds) if kinds else "No readable files")
        total = sum(r.size for r in summary.revisions.values())
        note = f"{_plural(n, 'file')} selected · {size_label(total)}"
        if summary.bad:
            note += f" · {len(summary.bad):,} skipped"
        elif self.sel_files is None and self.v_copy.get() and summary.files != [Path(self.v_folder.get().strip())]:
            note += " · Earlier _deid copies excluded"
        self._note(self.l_source, note, error=bool(summary.bad))
        if summary.bad:
            self.b_alert.configure(text=f"{len(summary.bad):,}")
            self.b_alert.grid()
        else:
            self.b_alert.grid_remove()
        self._refresh()

    def _bad_tooltip(self) -> str:
        if not self.summary or not self.summary.bad:
            return ""
        lines = [f"{_plural(len(self.summary.bad), 'file')} can't be read and will be "
                 "skipped (left unchanged):"]
        lines += [f"• {p.name}: {why}" for p, why in self.summary.bad[:10]]
        if len(self.summary.bad) > 10:
            lines.append(f"…and {len(self.summary.bad) - 10} more")
        return "\n".join(lines)

    def _show_bad(self) -> None:
        self._review()

    # ======================================================================
    # state of the controls
    # ======================================================================
    def _no_plus(self) -> bool:
        s = self.summary
        return bool(s and s.valid and not s.edfplus)

    def _no_annotations(self) -> bool:
        s = self.summary
        return bool(s and s.valid and not s.annotated)

    def _refresh(self) -> None:
        try:
            if not self.winfo_exists():
                return
        except tk.TclError:
            return                        # window already closed
        busy = self.worker is not None
        for w in self._inputs:
            w.state(["disabled"] if busy else ["!disabled"])
        if self.v_copy.get():
            self.l_output.configure(text="Numbered copies beside the originals" if self.v_neutral.get()
                                    else "Copies beside the originals · Source names retained",
                                    style="CardMuted.TLabel")
        else:
            self.l_output.configure(text="Overwrite originals · Keep a separate backup",
                                    style="Warning.TLabel")
        self.b_alert.state(["disabled"] if busy else ["!disabled"])
        if not busy:
            self.e_folder.state(["readonly"] if self.sel_files else ["!readonly"])
            if not self.v_folder.get() and not self._last:
                self.b_clear.state(["disabled"])
            if not self.summary or not self.summary.files:
                self.b_review.state(["disabled"])
            adding = self.sel_files or (self.summary and self.summary.files)
            self.b_files.configure(text="Add files" if adding else "Select files")
            if not self._last:
                self.b_results.state(["disabled"])
            if not self.v_copy.get():
                self.k_neutral.state(["disabled"])
            if self._no_plus():                  # sex/age live in EDF+ subfields
                for w in (self.k_sex, self.k_age):
                    w.state(["disabled"])
            if self._no_annotations():           # no annotation channel anywhere
                self.k_annot.state(["disabled"])
            if self.sel_files is not None or (self.summary and self.summary.files == [Path(self.v_folder.get().strip())]):
                self.k_recursive.state(["disabled"])
            if not self._output_dir():
                self.b_open.state(["disabled"])
            if self._opening:
                self.b_annot.state(["disabled"])
        n = self.summary.valid if self.summary else 0
        editing = (self.editor is not None and self.editor.winfo_exists()) or self._opening
        invalid = self.e_subject.instate(["invalid"]) or self.date.entry.instate(["invalid"])
        if busy or editing or invalid:   # never clean a file while its annotations are open
            if not busy and n:
                self.b_run.configure(text=f"Clean {_plural(n, 'file')}"
                                     + (" as copies" if self.v_copy.get() else ""))
            self.b_run.state(["disabled"])
        elif n:
            self.b_run.configure(text=f"Clean {_plural(n, 'file')}"
                                 + (" as copies" if self.v_copy.get() else ""))
            self.b_run.state(["!disabled"])
        else:
            self.b_run.configure(text="Clean")
            self.b_run.state(["disabled"])

    def _output_dir(self) -> Path | None:
        if self.sel_files:
            return self._selection_dir
        p = Path(self.v_folder.get().strip()) if self.v_folder.get().strip() else None
        if p is not None and self.summary and self.summary.files == [p]:
            return p.parent
        return p if p and self.summary else None

    def _open_annotations(self) -> None:
        if self.worker is not None or self._opening:
            return
        if self.editor is not None and self.editor.winfo_exists():
            self.editor.lift()
            self.editor.focus_set()
            return
        if self.sel_files and len(self.sel_files) == 1:
            self.open_editor(self.sel_files[0])
            return
        start = self._output_dir()
        name = filedialog.askopenfilename(
            parent=self.root, title="Recording to annotate",
            initialdir=str(start) if start else None,
            filetypes=[("EDF files", "*.edf *.EDF"), ("All files", "*.*")])
        if name:
            self.open_editor(Path(name))

    def open_editor(self, path: Path) -> None:
        """Read the file in the background (it can take a few seconds for a long
        recording), with the spinner showing, then open the editor window."""
        from .annotations import AnnotationDoc
        if self._opening or self.worker or (self.editor and self.editor.winfo_exists()):
            return
        self._opening = True
        self._stop_open.clear()
        self.b_cancel.state(["!disabled"])
        self.b_run.grid_remove()
        self.b_cancel.grid(row=0, column=5, sticky="ew")
        self._busy_note(f"Opening {path.name}…")
        result: queue.Queue = queue.Queue()
        cancelled = self._stop_open.is_set

        def work():
            try:
                result.put(("ok", AnnotationDoc.load(path, should_stop=cancelled)))
            except CancelledError:
                result.put(("cancelled", None))
            except (ValueError, OSError) as e:
                result.put(("error", str(e)))
            except Exception as e:  # never leave the window stuck
                result.put(("error", f"{type(e).__name__}: {e}"))
        try:
            threading.Thread(target=work, daemon=True).start()
        except RuntimeError as exc:
            result.put(("error", str(exc)))

        def wait():
            try:
                kind, value = result.get_nowait()
            except queue.Empty:
                self._open_job = self.after(50, wait)
                return
            self._opening = False
            self._open_job = None
            self._busy_note(None)
            self.b_cancel.grid_remove()
            self.b_run.grid()
            self._refresh()
            if kind == "cancelled" or self._stop_open.is_set():
                self.l_status.configure(text="Opening cancelled")
                return
            if kind == "error":
                messagebox.showerror(APP_NAME, f"Can't open the annotations of {path.name}:"
                                     f"\n\n{value}", parent=self.root)
                self._refresh()
                return
            try:
                self._show_editor(value)
            except Exception as exc:
                self._refresh()
                messagebox.showerror(APP_NAME, f"Could not display annotations.\n\n{exc}", parent=self.root)
        self._open_job = self.after(50, wait)
        self._refresh()

    def _busy_note(self, text: str | None) -> None:
        """Spinner + status text while the app works outside a clean run."""
        u = self.theme.u
        if text:
            self.spinner.grid(row=0, column=4, sticky="e", padx=(0, u(10)))
            self.spinner.start()
            self.l_status.configure(text=text)
        else:
            self.spinner.stop()
            self.spinner.grid_remove()
            self.l_status.configure(text="Ready")

    def _show_editor(self, doc) -> None:
        from .annot_gui import AnnotationEditor
        self.editor = AnnotationEditor(self.root, self.theme, doc, on_saved=self._schedule_scan)
        def editor_closed(e):
            if e.widget is self.editor:
                self.editor = None
                try:
                    self.after_idle(self._refresh)
                except tk.TclError:
                    pass                  # main window is closing too
        self.editor.bind("<Destroy>", editor_closed, add="+")
        self._refresh()

    def _open_folder(self) -> None:
        d = self._output_dir()
        if d:
            _open_in_explorer(d)

    def _note(self, label: ttk.Label, text: str, error: bool = False) -> None:
        label.configure(text=text, style="CardError.TLabel" if error else "CardHint.TLabel")

    # ======================================================================
    # validation
    # ======================================================================
    def _gather_options(self) -> Options:
        return Options(subject_id=self.v_subject.get(), target_date=self._date(),
                       date_mode="shift" if self.v_shift.get() else "fixed",
                       clear_time=self.v_time.get(),
                       keep_sex=self.v_sex.get(), keep_age=self.v_age.get(),
                       remove_annotations=self.v_annot.get(),
                       make_copy=self.v_copy.get(), verify_all=self.v_verify.get(),
                       neutral_names=self.v_copy.get() and self.v_neutral.get(),
                       recursive=self.v_recursive.get() and self.sel_files is None)

    def _date(self) -> date:
        try:
            return self.date.get()
        except ValueError:
            return DEFAULT_DATE

    def _check_date(self) -> bool:
        try:
            self.date.get()
        except ValueError as e:
            self._note(self.l_date, str(e), error=True)
            self.date.entry.state(["invalid"])
            self._refresh()
            return False
        self._note(self.l_date, "Earliest recording date · Keep day intervals" if self.v_shift.get() else DATE_HINT)
        self.date.entry.state(["!invalid"])
        self._refresh()
        return True

    def _check_subject(self) -> bool:
        try:
            validate_subject_id(self.v_subject.get())
        except ValueError as e:
            self._note(self.l_subject, str(e), error=True)
            self.e_subject.state(["invalid"])
            self._refresh()
            return False
        self._note(self.l_subject, SUBJECT_HINT)
        self.e_subject.state(["!invalid"])
        self._refresh()
        return True

    # ======================================================================
    # run
    # ======================================================================
    def _start(self) -> None:
        if not self._check_subject():
            self.e_subject.focus_set()
            return
        if not self._check_date():
            self.date.entry.focus_set()
            return
        if (self.worker is not None or self._opening or self.summary is None
                or (self.editor is not None and self.editor.winfo_exists())):
            return
        opts = self._gather_options()
        summary = self.summary
        reviewed = dict(summary.revisions)
        files = list(reviewed)
        if not files:
            return
        action = (f"Create {_plural(len(files), 'copy', 'copies')} in the source folders?"
                  if opts.make_copy else
                  f"This will permanently overwrite {_plural(len(files), 'original file')}.")
        total = size_label(sum(r.size for r in reviewed.values()))
        review = [f"Input size · {total}",
                  ("Earliest date" if opts.date_mode == "shift" else "Recording date")
                  + f" · {opts.target_date.isoformat()} · "
                  + ("Midnight" if opts.clear_time else "Original start time"),
                  "Check labels, transducers and filter descriptions for identifiers."]
        if opts.recursive and files != [Path(self.v_folder.get().strip())]:
            review.append("Include subfolders is on.")
        if not opts.make_copy:
            previous = sum(p.stem.casefold().endswith(opts.copy_suffix.casefold()) for p in files)
            if previous:
                review.append(f"Selection includes {_plural(previous, 'file')} ending in {opts.copy_suffix}.edf.")
        if opts.neutral_names:
            review.append("Copies will use numbered names in each source folder.")
        if summary.annotated and opts.remove_annotations:
            review.append("All event text will be removed. Record timing will be kept.")
        if not opts.neutral_names:
            review.append("Source filenames are retained in full or as copy stems.")
        if summary.annotated and not opts.remove_annotations:
            review.append("Annotation text will be kept and may contain identifiers.")
        if opts.keep_age and summary.edfplus:
            review.append("Age is kept only when the recording date changes and age is under 90.")
        if opts.keep_sex and summary.edfplus:
            review.append("Patient sex is retained where available.")
        if summary.bad:
            review.append(f"{len(summary.bad)} unreadable files will be skipped.")
        review.append("All sample bytes will be checked." if opts.verify_all else
                      "Verification covers headers and any scrubbed annotation channels.")
        if not opts.make_copy:
            review.append("Select Create copies to keep the originals.")
        if not messagebox.askyesno(APP_NAME, action + "\n\n" + "\n".join(review) + "\n\nContinue?",
                                   icon="warning", default="no", parent=self.root):
            return
        if self.summary is not summary or self._gather_options() != opts:
            self._schedule_scan()
            return
        self.stop_event.clear()
        folder = str(files[0].parent)
        self._active_summary = summary
        self._last = None
        self.last_output_dir = self._output_dir()
        messages, stop = self.queue, self.stop_event.is_set

        def work():
            try:
                res = run_batch(folder, opts, files=files, reviewed=reviewed,
                                progress=lambda i, n, name: messages.put(("progress", i, n, name)),
                                should_stop=stop)
                messages.put(("done", res))
            except Exception as e:  # never leave the window stuck
                messages.put(("error", str(e)))

        self.worker = threading.Thread(target=work, daemon=False)
        self._show_activity(True, len(files))
        self._refresh()
        try:
            self.worker.start()
        except RuntimeError as exc:
            messages.put(("error", str(exc)))
        self._ensure_polling()

    def _cancel(self) -> None:
        if self._opening:
            self._stop_open.set()
        else:
            self.stop_event.set()
        self.b_cancel.state(["disabled"])
        self.l_status.configure(text="Stopping…")

    def _show_activity(self, running: bool, total: int = 0) -> None:
        u = self.theme.u
        if running:
            self.progress.configure(maximum=total, value=0)
            self.progress.grid(row=5, column=0, sticky="ew", pady=(u(6), 0))
            self._cmd.columnconfigure(5, minsize=self.b_run.winfo_width())
            self.b_run.grid_remove()
            self.b_cancel.grid(row=0, column=5, sticky="ew")
            self.spinner.grid(row=0, column=4, sticky="e", padx=(0, u(10)))
            self.spinner.start()
            self.l_status.configure(text=f"Cleaning 0 of {total:,}…")
            self.b_cancel.state(["!disabled"])
            self.b_cancel.focus_set()
        else:
            self.spinner.stop()
            self.spinner.grid_remove()
            self.b_cancel.grid_remove()
            self.progress.grid_remove()
            self.b_run.grid()
            self._cmd.columnconfigure(5, minsize=0)

    def _poll(self) -> None:
        try:
            for _ in range(128):
                msg = self.queue.get_nowait()
                kind = msg[0]
                if kind == "scan":
                    _, token, summary, error = msg
                    if token == self.scan_token:
                        self._scan_running = False
                        self._scan_done(summary, error)
                elif kind == "progress":
                    _, i, n, _name = msg
                    self.progress.configure(value=i)
                    if not self.stop_event.is_set() and i < n:
                        self.l_status.configure(text=f"Cleaning {i + 1:,} of {n:,}…")
                elif kind == "done":
                    self._finish(msg[1])
                elif kind == "error":
                    self.worker = None
                    self._active_summary = None
                    self._show_activity(False)
                    self._refresh()
                    self._schedule_scan()
                    self.l_status.configure(text="Stopped by an error")
                    messagebox.showerror(APP_NAME, msg[1], parent=self.root)
        except queue.Empty:
            pass
        if self.worker is not None or self._scan_running:
            self._poll_job = self.after(40, self._poll)
        else:
            self._polling = False

    def _finish(self, res: BatchResult) -> None:
        self.worker = None
        summary = self._active_summary
        self._last = summary, res
        self._active_summary = None
        self._show_activity(False)
        self._refresh()
        if res.aborted:
            self.l_status.configure(text="Nothing was changed")
            messagebox.showerror(APP_NAME, res.aborted + "\n\nNothing was changed.",
                                 parent=self.root)
            self._schedule_scan()
            return
        ok, bad = res.ok, res.failed
        bad_changed = [f for f in bad if f.changed]
        bad_same = [f for f in bad if not f.changed]
        not_done = res.total - len(res.files)
        verb = "cleaned (as copies)" if self.v_copy.get() else "cleaned"
        parts = ["Stopped" if res.cancelled else "Done", f"{len(ok):,} cleaned"]
        if bad:
            parts.append(f"{len(bad):,} failed")
        if summary.bad:
            parts.append(f"{len(summary.bad):,} skipped")
        if res.cancelled:
            parts.append(f"{not_done:,} unchanged")
        self.l_status.configure(text=" · ".join(parts))

        lines = [f"{_plural(len(ok), 'file')} {verb}."]
        if res.cancelled:
            lines.append(f"\nStopped. Files not processed · {not_done:,}")
        kept = [f for f in ok if f.annotation_channel and not self.v_annot.get()]
        if kept:
            lines.append(f"\nAnnotations kept in {_plural(len(kept), 'file')}. "
                         "Check for names or dates before sharing.")
        removed = sum(f.annotations_removed for f in ok)
        if removed:
            lines.append(f"\n{_plural(removed, 'EDF+ annotation')} removed.")
        warned = [f for f in ok if f.warnings]
        # Native Windows message boxes do not scroll. Keep the actionable
        # counts here and the complete path-by-path detail in Last results.
        if warned:
            lines.append(f"{_plural(len(warned), 'file')} cleaned with warnings.")
        if bad_changed:
            lines.append(f"{_plural(len(bad_changed), 'file')} may be partly changed. "
                         "Check against a backup before use.")
        if bad_same:
            lines.append(f"{_plural(len(bad_same), 'file')} failed. Originals left unchanged.")
        attention = bad_changed or bad_same or warned
        if attention:
            first = attention[0]
            reason = first.error or first.warnings[0]
            excerpt = " ".join(f"{first.source.name} · {reason}".split())
            lines.append(excerpt[:160] + ("…" if len(excerpt) > 160 else ""))
        if summary.bad:
            lines.append(f"{len(summary.bad):,} skipped during scan.")
        lines.append("See Last results for all files and warnings.")
        if self.last_output_dir is None:
            show = messagebox.showwarning if attention or summary.bad else messagebox.showinfo
            show(APP_NAME, "\n".join(lines), parent=self.root)
            self._schedule_scan()
            return
        lines.append("\nOpen the folder now?")
        if messagebox.askyesno(APP_NAME, "\n".join(lines), parent=self.root,
                               icon="warning" if attention or summary.bad or res.cancelled else "info",
                               default="no"):
            if self.last_output_dir:
                _open_in_explorer(self.last_output_dir)
        self._schedule_scan()

    def on_close(self) -> None:
        if self.worker is not None:
            messagebox.showinfo(APP_NAME, "Please wait until the current file is finished "
                                "(or press Cancel), so no file is left half-written.",
                                parent=self.root)
            return
        ed = self.editor
        if ed is not None and ed.winfo_exists():
            if ed.saving:
                messagebox.showinfo(APP_NAME, "Please wait until the current annotation task finishes.", parent=self.root)
                return
            ed._close()        # asks to save unsaved changes (Save / Don't save / Cancel)
            self._close_after_editor()
            return
        self.root.destroy()

    def _close_after_editor(self) -> None:
        """Close the app once the editor has closed (after saving, if chosen).
        If the user cancelled, or the save failed, the app stays open."""
        ed = self.editor
        if ed is None or not ed.winfo_exists():
            self.root.destroy()
        elif ed.saving:
            self.after(100, self._close_after_editor)


def _work_area(root):
    """Use the Windows work area so the taskbar cannot cover the commands."""
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes
        rect = wintypes.RECT()
        if ctypes.windll.user32.SystemParametersInfoW(48, 0, ctypes.byref(rect), 0):
            return rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top
    return 0, 0, root.winfo_screenwidth(), root.winfo_screenheight() - 48


def _place_window(root, app):
    root.update_idletasks()
    x, y, width, height = _work_area(root)
    u = app.theme.u
    max_w, max_h = max(1, width - u(24)), max(1, height - u(60))
    w, h = app.winfo_reqwidth(), app.winfo_reqheight()
    # Leave room for the progress bar that appears during a run.
    if w > max_w or h + u(20) > max_h:
        app.grid_forget()
        canvas = tk.Canvas(root, highlightthickness=0, borderwidth=0)
        canvas.grid(row=0, column=0, sticky="nsew")
        window = canvas.create_window(0, 0, window=app, anchor="nw")
        if h + u(20) > max_h - u(22):
            bar = ttk.Scrollbar(root, orient="vertical", command=canvas.yview)
            bar.grid(row=0, column=1, sticky="ns")
            canvas.configure(yscrollcommand=bar.set)
            w += u(22)
        if w > max_w:
            bar = ttk.Scrollbar(root, orient="horizontal", command=canvas.xview)
            bar.grid(row=1, column=0, sticky="ew")
            canvas.configure(xscrollcommand=bar.set)
            h += u(22)

        def fit(event):
            canvas.itemconfigure(window, width=max(event.width, app.winfo_reqwidth()))
            canvas.configure(scrollregion=canvas.bbox(window))

        canvas.bind("<Configure>", fit)
        app.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox(window)))
        w, h = min(w, max_w), min(h + u(20), max_h)
        root.geometry(f"{w}x{h}")
    root.minsize(w, h)
    root.geometry(f"+{max(0, x + (width - w) // 2)}+{max(0, y + (height - h - u(60)) // 2)}")


def main(paths=()) -> None:
    _enable_hidpi()
    root = tk.Tk()
    root.withdraw()
    root.title(f"{APP_NAME} {__version__}")
    _set_icon(root)
    app = App(root)
    if paths:
        if len(paths) == 1 and Path(paths[0]).suffix.lower() not in EDF_EXTENSIONS:
            app.v_folder.set(paths[0])
        else:
            app._use_files([Path(p) for p in paths])
    root.protocol("WM_DELETE_WINDOW", app.on_close)
    _place_window(root, app)
    root.deiconify()
    root.mainloop()


if __name__ == "__main__":
    main()
