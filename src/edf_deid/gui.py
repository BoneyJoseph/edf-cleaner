"""BNEL EDF Cleaner window (BNEL Dicom Cleaner look and layout)."""

from __future__ import annotations

import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
from datetime import date
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from . import APP_NAME, CREDIT, __version__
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
from .widgets import ResearchBanner, Spinner, Tooltip

try:  # drag and drop is optional: the app works without it
    from tkinterdnd2 import DND_FILES, TkinterDnD
except Exception:  # pragma: no cover
    DND_FILES = TkinterDnD = None

ASSETS = Path(__file__).resolve().parent / "assets"
DEFAULT_DATE = date(2000, 1, 1)
SUBJECT_HINT = (f"Optional. Plain letters, digits and symbols, up to "
                f"{MAX_SUBJECT_ID_LEN} characters.")
DATE_HINT = "Default 2000-01-01. Every file gets this date; the start time is kept."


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
        if sys.platform == "win32":
            os.startfile(str(path))  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(path)])
        else:
            subprocess.Popen(["xdg-open", str(path)])
    except Exception:
        pass


class App(ttk.Frame):
    def __init__(self, root: tk.Tk):
        self.theme = Theme(root)
        u = self.theme.u
        super().__init__(root, padding=(u(12), u(10), u(12), u(4)))
        self.root = root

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
        self.last_output_dir: Path | None = None
        self.editor = None          # open annotation editor, if any
        self._opening = False       # editor file being read in the background

        self.v_folder = tk.StringVar()
        self.v_subject = tk.StringVar()
        self.v_recursive = tk.BooleanVar(value=False)
        self.v_copy = tk.BooleanVar(value=False)
        self.v_verify = tk.BooleanVar(value=False)
        self.v_neutral = tk.BooleanVar(value=False)
        self.v_annot = tk.BooleanVar(value=False)
        self.v_sex = tk.BooleanVar(value=False)
        self.v_age = tk.BooleanVar(value=False)

        self._build()
        self.grid(sticky="nsew")
        root.columnconfigure(0, weight=1)
        root.rowconfigure(0, weight=1)

        self.v_folder.trace_add("write", lambda *_: self._path_edited())
        self.v_recursive.trace_add("write", lambda *_: self._schedule_scan())
        self.v_copy.trace_add("write", lambda *_: self._schedule_scan())
        self.v_subject.trace_add("write", lambda *_: self._check_subject())
        self._enable_drop()
        self.bind("<Destroy>", self._on_destroy, add="+")
        self._refresh()
        self._start_scan()          # shows the drop hint straight away

    def _on_destroy(self, event) -> None:
        """Cancel pending timers when the window closes (no stray callbacks)."""
        if event.widget is self and self._scan_job:
            try:
                self.after_cancel(self._scan_job)
            except tk.TclError:
                pass
            self._scan_job = None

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
        self.columnconfigure(0, weight=1, minsize=u(756))   # natural height, fixed minimum width

        # --- header: icon + title on the left, research banner on the right ---
        head = ttk.Frame(self)
        head.grid(row=0, column=0, sticky="ew", pady=(0, u(10)))
        head.columnconfigure(1, weight=1)
        size = min((24, 32, 48, 64), key=lambda n: abs(n - 28 * t.factor))
        self._title_icon = tk.PhotoImage(master=self.root,
                                         file=str(ASSETS / f"app-icon-{size}.png"))
        title = ttk.Frame(head)
        title.grid(row=0, column=0, sticky="w")
        ttk.Label(title, image=self._title_icon).grid(row=0, column=0, padx=(0, u(10)))
        ttk.Label(title, text=APP_NAME, style="Title.TLabel").grid(row=0, column=1)
        self.banner = ResearchBanner(head, scale=t.factor)
        self.banner.grid(row=0, column=2, sticky="e")
        head.bind("<Configure>", lambda e: self.banner.fit(
            e.width - title.winfo_reqwidth() - u(24)))

        # --- Source card ---
        c = self._card(1)
        c.columnconfigure(0, weight=1)
        top = ttk.Frame(c, style="Inner.TFrame")
        top.grid(row=0, column=0, sticky="ew", pady=(0, u(8)))
        top.columnconfigure(0, weight=1)
        ttk.Label(top, text="Source", style="CardHeading.TLabel").grid(row=0, column=0, sticky="w")
        self.l_summary = ttk.Label(top, text="", style="CardMuted.TLabel")
        self.l_summary.grid(row=0, column=1, sticky="e")
        self.b_alert = ttk.Button(top, text="", image=t.icon("alert-amber"), compound="left",
                                  style="Chip.TButton", command=self._show_bad)
        self.b_alert.grid(row=0, column=2, sticky="e", padx=(u(8), 0))
        self.b_alert.grid_remove()
        Tooltip(self.b_alert, self._bad_tooltip)

        self.e_folder = ttk.Entry(c, textvariable=self.v_folder)
        self.e_folder.grid(row=1, column=0, sticky="ew")
        low = ttk.Frame(c, style="Inner.TFrame")
        low.grid(row=2, column=0, sticky="ew", pady=(u(6), 0))
        low.columnconfigure(0, weight=1)
        self.l_source = ttk.Label(low, text="", style="CardHint.TLabel")
        self.l_source.grid(row=0, column=0, sticky="w")
        self.k_recursive = ttk.Checkbutton(low, text="Include subfolders",
                                           variable=self.v_recursive)
        self.k_recursive.grid(row=0, column=1, sticky="e")

        # --- Settings card (row labels on the left, like the Dicom Cleaner) ---
        c = self._card(2, pady=(u(12), 0))
        c.columnconfigure(2, weight=1)
        c.columnconfigure(0, minsize=u(104))
        c.columnconfigure(1, minsize=u(112))

        def row_label(text, row):
            ttk.Label(c, text=text, style="RowLabel.TLabel").grid(
                row=row, column=0, sticky="nw", pady=(u(5) if row == 0 else u(4) if row == 5 else u(11), 0))

        row_label("Replace", 0)
        ttk.Label(c, text="Subject ID", style="Card.TLabel").grid(
            row=0, column=1, sticky="w", pady=(u(5), 0))
        self.e_subject = ttk.Entry(c, textvariable=self.v_subject)
        self.e_subject.grid(row=0, column=2, sticky="ew")
        self.l_subject = ttk.Label(c, text=SUBJECT_HINT, style="CardHint.TLabel")
        self.l_subject.grid(row=1, column=2, sticky="w", pady=(u(3), u(8)))

        ttk.Label(c, text="Recording date", style="Card.TLabel").grid(
            row=2, column=1, sticky="w")
        self.date = DatePicker(c, DEFAULT_DATE, MIN_YEAR, MAX_YEAR,
                               on_change=self._check_date, icon=t.icon("calendar"))
        self.date.grid(row=2, column=2, sticky="w")
        Tooltip(self.date.button, "Pick a date")
        self.l_date = ttk.Label(c, text=DATE_HINT, style="CardHint.TLabel")
        self.l_date.grid(row=3, column=2, sticky="w", pady=(u(3), 0))

        ttk.Separator(c).grid(row=4, column=0, columnspan=3, sticky="ew", pady=u(12))

        row_label("Output", 5)
        self.k_copy = ttk.Checkbutton(
            c, variable=self.v_copy,
            text="Create a de-identified copy in the same folder (keeps the originals)")
        self.k_copy.grid(row=5, column=1, columnspan=2, sticky="w", pady=(u(3), 0))

        review = ttk.Frame(c, style="Inner.TFrame")
        review.grid(row=6, column=1, columnspan=2, sticky="w", pady=(u(8), 0))
        self.k_neutral = ttk.Checkbutton(review, variable=self.v_neutral,
                                         text="Use numbered copy names")
        self.k_neutral.grid(row=0, column=0, sticky="w", padx=(0, u(20)))
        Tooltip(self.k_neutral, "Use recording_000001_deid.edf and similar names for copies.")
        self.k_verify = ttk.Checkbutton(review, variable=self.v_verify,
                                        text="Verify all samples (slower)")
        self.k_verify.grid(row=0, column=1, sticky="w")
        Tooltip(self.k_verify, "Compare the entire recording using SHA-256. This reads all EEG data.")

        row_label("EDF+ files", 7)
        c.grid_rowconfigure(6, pad=0)
        plus = ttk.Frame(c, style="Inner.TFrame")
        plus.grid(row=7, column=1, columnspan=2, sticky="w", pady=(u(10), 0))
        self.k_sex = ttk.Checkbutton(plus, variable=self.v_sex, text="Keep patient sex")
        self.k_age = ttk.Checkbutton(plus, variable=self.v_age, text="Keep age at recording")
        self.k_annot = ttk.Checkbutton(plus, variable=self.v_annot, text="Remove all annotations")
        for i, w in enumerate((self.k_sex, self.k_age, self.k_annot)):
            w.grid(row=0, column=i, sticky="w", padx=(0, u(20)))
        Tooltip(self.k_age, "The birthdate moves with the recording date, so the age "
                            "is preserved in days. Ages of 90 and over and unshifted birthdates are removed.")
        self._plus_tip = Tooltip(plus, lambda: "This selection has no EDF+ files."
                                 if self._no_plus() else "")
        Tooltip(self.k_annot, lambda: "None of the selected files has an annotation "
                "channel." if self._no_annotations() else "")

        # --- command row ---
        cmd = ttk.Frame(self)
        cmd.grid(row=3, column=0, sticky="ew", pady=(u(12), 0))
        cmd.columnconfigure(4, weight=1)
        def icon(kind, normal=""):   # grey icon when the button is disabled
            return (t.icon(kind, normal), "disabled", t.icon(kind, "muted"))

        self.b_folder = ttk.Button(cmd, text="Import folder", image=icon("folder"),
                                   compound="left", command=self._browse_folder)
        self.b_files = ttk.Button(cmd, text="Add files", image=icon("add"),
                                  compound="left", command=self._browse_files)
        self.b_open = ttk.Button(cmd, text="Open folder", image=icon("open"),
                                 compound="left", command=self._open_folder)
        self.b_annot = ttk.Button(cmd, text="Annotations…", image=icon("notes"),
                                  compound="left", command=self._open_annotations)
        for i, b in enumerate((self.b_folder, self.b_files, self.b_open, self.b_annot)):
            b.grid(row=0, column=i, padx=(0, u(8)))
        Tooltip(self.b_annot, "View, add, edit and delete the annotations of one recording")
        self.b_run = ttk.Button(cmd, text="Clean", image=icon("clean", "white"),
                                compound="left", style="Accent.TButton", command=self._start)
        self.b_run.grid(row=0, column=5, sticky="e")
        Tooltip(self.b_run, lambda: "Close the annotation window to clean files."
                if self.editor is not None and self.editor.winfo_exists() else "")
        # while running, Clean is replaced by Cancel (same place, same width)
        # with a spinner just to its left
        self.spinner = Spinner(cmd, size=u(18))
        self.b_cancel = ttk.Button(cmd, text="Cancel", image=(t.icon("stop"), "disabled",
                                   t.icon("stop", "muted")), compound="left",
                                   command=self._cancel)
        self._cmd = cmd

        # --- status footer: status ........ credit ---
        foot = ttk.Frame(self)
        foot.grid(row=4, column=0, sticky="ew", pady=(u(10), u(4)))
        foot.columnconfigure(0, weight=1)
        # width=1: long status text is clipped instead of widening the window
        self.l_status = ttk.Label(foot, text="Ready", style="Status.TLabel", width=1)
        self.l_status.grid(row=0, column=0, sticky="ew")
        ttk.Label(foot, text=CREDIT, style="Credit.TLabel").grid(
            row=0, column=1, sticky="e", padx=(u(16), 0))

        self._inputs = [self.e_folder, self.k_recursive, self.e_subject, self.date,
                        self.k_copy, self.k_neutral, self.k_verify, self.k_sex, self.k_age, self.k_annot,
                        self.b_folder, self.b_files, self.b_open, self.b_annot]

    # ======================================================================
    # selection: folder, individual files, drag and drop
    # ======================================================================
    def _set_path_text(self, text: str) -> None:
        self._setting_path = True
        self.v_folder.set(text)
        self._setting_path = False

    def _path_edited(self) -> None:
        if not self._setting_path:
            self.sel_files = None          # typing a path means folder mode again
        self._schedule_scan()

    def _browse_folder(self) -> None:
        folder = filedialog.askdirectory(parent=self.root, title="Folder with EDF files")
        if folder:
            self.sel_files = None
            self._set_path_text(str(Path(folder)))
            self._schedule_scan()

    def _browse_files(self) -> None:
        names = filedialog.askopenfilenames(
            parent=self.root, title="EDF files",
            filetypes=[("EDF files", "*.edf *.EDF"), ("All files", "*.*")])
        if names:
            self._use_files([Path(n) for n in names])

    def _use_files(self, files: list[Path]) -> None:
        self.sel_files = sorted(set(files))
        self._set_path_text(str(self.sel_files[0].parent))
        self._schedule_scan()

    def _enable_drop(self) -> None:
        self.dnd = False
        if TkinterDnD is None:
            return
        try:
            TkinterDnD._require(self.root)
        except Exception:
            return
        self.dnd = True

        def register(w):
            try:
                w.drop_target_register(DND_FILES)
                w.dnd_bind("<<Drop>>", self._on_drop)
            except Exception:
                pass
            for child in w.winfo_children():
                register(child)
        register(self.root)

    def _on_drop(self, event):
        if self.worker:
            return event.action
        paths = [Path(p) for p in self.root.tk.splitlist(event.data)]
        dirs = [p for p in paths if p.is_dir()]
        edfs = [p for p in paths if p.is_file() and p.suffix.lower() in EDF_EXTENSIONS]
        if len(dirs) == 1 and len(paths) == 1:
            self.sel_files = None
            self._set_path_text(str(dirs[0]))
            self._schedule_scan()
        elif edfs and len(edfs) == len(paths):
            self._use_files(edfs)
        else:
            self._note(self.l_source, "Drop one folder, or .edf files", error=True)
            self.after(2500, self._restore_source_note)
        return event.action

    def _restore_source_note(self) -> None:
        if self._scan_running:
            self._note(self.l_source, "Checking files…")
        elif self.summary is not None:
            self._scan_done(self.summary, None)
        else:
            self._schedule_scan()

    # ======================================================================
    # background scan of the selection (headers only)
    # ======================================================================
    def _schedule_scan(self) -> None:
        # Invalidate synchronously, including during the debounce interval.
        self.scan_token += 1
        self.summary = None
        self._scan_running = False
        self._scan_message("Checking selection…")
        if self._scan_job:
            self.after_cancel(self._scan_job)
        self._scan_job = self.after(250, self._start_scan)

    def _start_scan(self) -> None:
        self._scan_job = None
        try:
            if not self.winfo_exists():
                return
        except tk.TclError:
            return
        self.scan_token += 1
        token = self.scan_token
        self.summary = None
        self._scan_running = False
        folder = self.v_folder.get().strip()
        if self.sel_files is None and not folder:
            self._scan_message("Drop a folder here, or use Import folder"
                               if self.dnd else "Use Import folder or Add files")
            return
        self._scan_message("Checking files…")
        opts = self._gather_options()
        files = tuple(self.sel_files) if self.sel_files is not None else None

        def work():
            try:
                found = [f for f in files if f.is_file()] if files is not None \
                    else find_edf_files(folder, opts)
                summary = scan(found, should_stop=lambda: token != self.scan_token)
                self.queue.put(("scan", token, summary, None))
            except OSError as e:
                self.queue.put(("scan", token, None, str(e)))
        self._scan_running = True
        threading.Thread(target=work, daemon=True).start()
        self._ensure_polling()

    def _ensure_polling(self) -> None:
        """One poll loop at a time; it runs while a scan or a clean is active."""
        if not self._polling:
            self._polling = True
            self.after(40, self._poll)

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
            self._scan_message("No EDF files found", error=True)
            return
        kinds = []
        if summary.edfplus:
            kinds.append(f"{summary.edfplus:,} EDF+")
        if summary.plain:
            kinds.append(f"{summary.plain:,} EDF")
        self.l_summary.configure(text=" · ".join([_plural(n, "file")] + kinds))
        what = (f"{_plural(n, 'file')} selected" if self.sel_files is not None
                else f"{_plural(n, 'EDF file')} in this folder"
                + (" and its subfolders" if self.v_recursive.get() else ""))
        self._note(self.l_source, what)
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
        text = self._bad_tooltip()
        if text:
            messagebox.showinfo(APP_NAME, text, parent=self.root)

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
        if not busy:
            if not self.v_copy.get():
                self.k_neutral.state(["disabled"])
            if self._no_plus():                  # sex/age live in EDF+ subfields
                for w in (self.k_sex, self.k_age):
                    w.state(["disabled"])
            if self._no_annotations():           # no annotation channel anywhere
                self.k_annot.state(["disabled"])
            if self.sel_files is not None:
                self.k_recursive.state(["disabled"])
            if not self._output_dir():
                self.b_open.state(["disabled"])
            if self._opening:
                self.b_annot.state(["disabled"])
        n = self.summary.valid if self.summary else 0
        editing = (self.editor is not None and self.editor.winfo_exists()) or self._opening
        if busy or editing:   # never clean a file while its annotations are open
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
            return self.sel_files[0].parent
        p = Path(self.v_folder.get().strip()) if self.v_folder.get().strip() else None
        return p if p and self.summary else None

    def _open_annotations(self) -> None:
        if self.worker is not None:
            return
        if self.editor is not None and self.editor.winfo_exists():
            self.editor.lift()
            self.editor.focus_set()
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
        if self._opening:
            return
        self._opening = True
        self._busy_note(f"Opening {path.name}…")
        result: queue.Queue = queue.Queue()

        def work():
            try:
                result.put(("ok", AnnotationDoc.load(path)))
            except (ValueError, OSError) as e:
                result.put(("error", str(e)))
            except Exception as e:  # never leave the window stuck
                result.put(("error", f"{type(e).__name__}: {e}"))
        threading.Thread(target=work, daemon=True).start()

        def wait():
            try:
                kind, value = result.get_nowait()
            except queue.Empty:
                self.after(50, wait)
                return
            self._opening = False
            self._busy_note(None)
            if kind == "error":
                messagebox.showerror(APP_NAME, f"Can't open the annotations of {path.name}:"
                                     f"\n\n{value}", parent=self.root)
                self._refresh()
                return
            self._show_editor(value)
        self.after(50, wait)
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
                try:
                    self.after(50, self._refresh)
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
                       date_mode="fixed",   # only the date changes; time is kept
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
            return False
        self._note(self.l_date, DATE_HINT)
        self.date.entry.state(["!invalid"])
        return True

    def _check_subject(self) -> bool:
        try:
            validate_subject_id(self.v_subject.get())
        except ValueError as e:
            self._note(self.l_subject, str(e), error=True)
            self.e_subject.state(["invalid"])
            return False
        self._note(self.l_subject, SUBJECT_HINT)
        self.e_subject.state(["!invalid"])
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
        review = ["Check channel labels, transducers and filter descriptions for identifiers."]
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
            review.append("Select Create a de-identified copy to keep the originals.")
        if not messagebox.askyesno(APP_NAME, action + "\n\n" + "\n".join(review) + "\n\nContinue?",
                                   icon="warning", default="no", parent=self.root):
            return
        if self.summary is not summary or self._gather_options() != opts:
            self._schedule_scan()
            return
        self.stop_event.clear()
        folder = self.v_folder.get().strip() or str(files[0].parent)
        self.last_output_dir = self._output_dir()

        def work():
            try:
                res = run_batch(folder, opts, files=files, reviewed=reviewed,
                                progress=lambda i, n, name: self.queue.put(("progress", i, n, name)),
                                should_stop=self.stop_event.is_set)
                self.queue.put(("done", res))
            except Exception as e:  # never leave the window stuck
                self.queue.put(("error", str(e)))

        self.worker = threading.Thread(target=work, daemon=True)
        self._show_activity(True, len(files))
        self._refresh()
        self.worker.start()
        self._ensure_polling()

    def _cancel(self) -> None:
        self.stop_event.set()
        self.b_cancel.state(["disabled"])
        self.l_status.configure(text="Stopping…")

    def _show_activity(self, running: bool, total: int = 0) -> None:
        u = self.theme.u
        if running:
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
            self.b_run.grid()
            self._cmd.columnconfigure(5, minsize=0)

    def _poll(self) -> None:
        try:
            while True:
                msg = self.queue.get_nowait()
                kind = msg[0]
                if kind == "scan":
                    _, token, summary, error = msg
                    if token == self.scan_token:
                        self._scan_running = False
                        self._scan_done(summary, error)
                elif kind == "progress":
                    _, i, n, _name = msg
                    if not self.stop_event.is_set() and i < n:
                        self.l_status.configure(text=f"Cleaning {i + 1:,} of {n:,}…")
                elif kind == "done":
                    self._finish(msg[1])
                elif kind == "error":
                    self.worker = None
                    self._show_activity(False)
                    self._refresh()
                    self.l_status.configure(text="Stopped by an error")
                    messagebox.showerror(APP_NAME, msg[1], parent=self.root)
        except queue.Empty:
            pass
        if self.worker is not None or self._scan_running:
            self.after(40, self._poll)
        else:
            self._polling = False

    def _finish(self, res: BatchResult) -> None:
        self.worker = None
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
            parts.append(f"{len(bad):,} skipped")
        if res.cancelled:
            parts.append(f"{not_done:,} unchanged")
        self.l_status.configure(text=" · ".join(parts))

        lines = [f"{_plural(len(ok), 'file')} {verb}."]
        if res.cancelled:
            lines.append(f"\nStopped. {_plural(not_done, 'file')} were not changed.")
        kept = [f for f in ok if f.annotation_channel and not self.v_annot.get()]
        if kept:
            lines.append(f"\n{_plural(len(kept), 'file')} have an annotation channel, "
                         "kept unchanged. If annotations were typed by hand, check them "
                         "for names or dates before sharing.")
        removed = sum(f.annotations_removed for f in ok)
        if removed:
            lines.append(f"\n{_plural(removed, 'EDF+ annotation')} removed.")
        warned = [f for f in ok if f.warnings]
        if warned:
            lines.append(f"\n{_plural(len(warned), 'file')} cleaned, but:")
            lines += [f"• {f.source.name}: {w}" for f in warned[:6] for w in f.warnings]
        if bad_changed:
            lines.append(f"\n{_plural(len(bad_changed), 'file')} failed after writing "
                         "had started and may be partly changed. Check these files:")
            lines += [f"• {f.source.name}: {f.error}" for f in bad_changed[:10]]
            if len(bad_changed) > 10:
                lines.append(f"…and {len(bad_changed) - 10:,} more")
        if bad_same:
            lines.append(f"\n{_plural(len(bad_same), 'file')} skipped and left unchanged:")
            lines += [f"• {f.source.name}: {f.error}" for f in bad_same[:10]]
            if len(bad_same) > 10:
                lines.append(f"…and {len(bad_same) - 10:,} more")
        lines.append("\nOpen the folder now?")
        if messagebox.askyesno(APP_NAME, "\n".join(lines), parent=self.root,
                               icon="warning" if bad or res.cancelled else "info",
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
                messagebox.showinfo(APP_NAME, "Please wait until the annotations have been "
                                    "saved.", parent=self.root)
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


def main() -> None:
    _enable_hidpi()
    root = tk.Tk()
    root.title(f"{APP_NAME} {__version__}")
    _set_icon(root)
    app = App(root)
    root.protocol("WM_DELETE_WINDOW", app.on_close)
    root.update_idletasks()
    root.minsize(root.winfo_reqwidth(), root.winfo_reqheight())
    root.resizable(True, False)
    root.mainloop()


if __name__ == "__main__":
    main()
