"""Tkinter GUI with the Sun Valley (Windows 11 / Fluent) theme."""

from __future__ import annotations

import queue
import sys
import threading
import tkinter as tk
from datetime import date
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from . import APP_NAME, CREDIT, SUBTITLE
from .core import (MAX_SUBJECT_ID_LEN, MAX_YEAR, MIN_YEAR, BatchResult, Options,
                   find_edf_files, run_batch, validate_subject_id)
from .datepicker import DatePicker

DEFAULT_DATE = date(2000, 1, 1)
DATE_HINT = ("Default 2000-01-01. Every file gets this date; "
             "the start time is kept.")
PAD = 16


def _enable_hidpi() -> None:
    """Crisp text on Windows high-DPI screens (otherwise Tk is bitmap-scaled
    and looks blurry - a big part of the 'old app' look)."""
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass


def _set_icon(root: tk.Tk) -> None:
    """Window + taskbar icon (the exe itself gets the .ico from PyInstaller)."""
    assets = Path(__file__).resolve().parent / "assets"
    try:
        if sys.platform == "win32":
            import ctypes   # own taskbar group/icon instead of python.exe's
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("BNEL.EDFCleaner")
            root.iconbitmap(default=str(assets / "app-icon.ico"))
        else:
            imgs = [tk.PhotoImage(file=str(assets / f"app-icon-{n}.png")) for n in (16, 32, 64)]
            imgs.append(tk.PhotoImage(file=str(assets / "app-icon.png")))
            root.iconphoto(True, *imgs)
            root._icon_refs = imgs          # keep references alive
    except Exception:
        pass   # an icon problem must never stop the app


def _apply_theme(root: tk.Tk) -> str:
    mode = "light"
    try:
        import darkdetect
        mode = (darkdetect.theme() or "light").lower()
    except Exception:
        pass
    try:
        import sv_ttk
        sv_ttk.set_theme(mode)
    except Exception:
        mode = "light"
    return mode


class App(ttk.Frame):
    def __init__(self, root: tk.Tk):
        super().__init__(root, padding=(PAD, PAD - 4, PAD, 8))
        self.root = root
        self.mode = _apply_theme(root)
        dark = self.mode == "dark"
        self.muted = "#a0a0a0" if dark else "#616161"
        self.err = "#ff99a4" if dark else "#c42b1c"
        style = ttk.Style()
        style.configure("Muted.TLabel", foreground=self.muted, font="SunValleyCaptionFont")
        style.configure("Error.TLabel", foreground=self.err, font="SunValleyCaptionFont")
        style.configure("Title.TLabel", font="SunValleySubtitleFont")
        style.configure("Section.TLabel", font="SunValleyBodyStrongFont")

        self.queue: queue.Queue = queue.Queue()
        self.worker: threading.Thread | None = None
        self._count_job = None

        self.v_folder = tk.StringVar()
        self.v_subject = tk.StringVar()
        self.v_recursive = tk.BooleanVar(value=False)
        self.v_copy = tk.BooleanVar(value=False)
        self.v_annot = tk.BooleanVar(value=False)
        self.v_sex = tk.BooleanVar(value=False)
        self.v_age = tk.BooleanVar(value=False)

        self._build()
        self.grid(sticky="nsew")
        root.columnconfigure(0, weight=1)
        root.rowconfigure(0, weight=1)

        self.v_folder.trace_add("write", lambda *_: self._schedule_count())
        self.v_recursive.trace_add("write", lambda *_: self._schedule_count())
        self.v_copy.trace_add("write", lambda *_: self._schedule_count())
        self.v_subject.trace_add("write", lambda *_: self._check_subject())

    # --- layout ------------------------------------------------------------

    def _note(self, label: ttk.Label, text: str, error: bool = False) -> None:
        label.configure(text=text, foreground=self.err if error else self.muted)

    def _card(self, row: int, title: str) -> ttk.Frame:
        ttk.Label(self, text=title, style="Section.TLabel").grid(
            row=row, column=0, sticky="w", pady=(12, 4))
        card = ttk.Frame(self, style="Card.TFrame", padding=(14, 10))
        card.grid(row=row + 1, column=0, sticky="ew")
        card.columnconfigure(0, minsize=118)   # same label column in every card
        card.columnconfigure(1, weight=1)
        return card

    def _build(self) -> None:
        self.columnconfigure(0, weight=1)
        ttk.Label(self, text=APP_NAME, style="Title.TLabel").grid(
            row=0, column=0, sticky="w")
        ttk.Label(self, style="Muted.TLabel",
                  text=f"{SUBTITLE}: removes patient and recording details from "
                       "EDF and EDF+ files.").grid(row=1, column=0, sticky="w")

        # Files
        c = self._card(2, "Files")
        ttk.Label(c, text="Folder").grid(row=0, column=0, sticky="w", padx=(0, 12))
        self.e_folder = ttk.Entry(c, textvariable=self.v_folder)
        self.e_folder.grid(row=0, column=1, sticky="ew")
        self.b_browse = ttk.Button(c, text="Browse…", command=self._browse)
        self.b_browse.grid(row=0, column=2, padx=(8, 0))
        sub = ttk.Frame(c)
        sub.grid(row=1, column=1, columnspan=2, sticky="ew", pady=(6, 0))
        sub.columnconfigure(0, weight=1)
        self.l_count = ttk.Label(sub, text="No folder selected", style="Muted.TLabel")
        self.l_count.grid(row=0, column=0, sticky="w")
        self.s_recursive = ttk.Checkbutton(sub, text="Include subfolders",
                                           variable=self.v_recursive,
                                           style="Switch.TCheckbutton")
        self.s_recursive.grid(row=0, column=1, sticky="e")

        # Replacement values
        c = self._card(4, "Replace with")
        ttk.Label(c, text="Subject ID").grid(row=0, column=0, sticky="w", padx=(0, 12))
        self.e_subject = ttk.Entry(c, textvariable=self.v_subject)
        self.e_subject.grid(row=0, column=1, columnspan=2, sticky="ew")
        self.l_subject = ttk.Label(
            c, style="Muted.TLabel",
            text=f"Optional. Plain letters, digits and symbols, up to "
                 f"{MAX_SUBJECT_ID_LEN} characters.")
        self.l_subject.grid(row=1, column=1, columnspan=2, sticky="w", pady=(4, 8))

        ttk.Label(c, text="Recording date").grid(row=2, column=0, sticky="w", padx=(0, 12))
        self.date = DatePicker(c, DEFAULT_DATE, MIN_YEAR, MAX_YEAR,
                               on_change=self._check_date)
        self.date.grid(row=2, column=1, columnspan=2, sticky="w")
        self.l_date = ttk.Label(c, style="Muted.TLabel", text=DATE_HINT)
        self.l_date.grid(row=3, column=1, columnspan=2, sticky="w", pady=(4, 0))

        # Options
        c = self._card(6, "Options")
        self.k_copy = ttk.Checkbutton(
            c, variable=self.v_copy,
            text="Create a de-identified copy in the same folder (keeps the originals)")
        self.k_sex = ttk.Checkbutton(c, variable=self.v_sex,
                                     text="Keep patient sex (EDF+ files)")
        self.k_age = ttk.Checkbutton(c, variable=self.v_age,
                                     text="Keep age at recording (EDF+ files)")
        self.k_annot = ttk.Checkbutton(c, variable=self.v_annot,
                                       text="Remove all EDF+ annotations")
        rows = [(self.k_copy, None),
                (self.k_sex, None),
                (self.k_age, "The birthdate moves with the recording date, so the "
                             "age stays exact; ages of 90 and over are removed."),
                (self.k_annot, "Off: annotations are kept exactly as they are.")]
        r = 0
        for w, hint in rows:
            w.grid(row=r, column=0, columnspan=3, sticky="w", pady=(0 if r == 0 else 4, 0))
            r += 1
            if hint:
                ttk.Label(c, style="Muted.TLabel", text=hint).grid(
                    row=r, column=0, columnspan=3, sticky="w", padx=(28, 0))
                r += 1
        ttk.Label(c, style="Muted.TLabel",
                  text="Signal data is never changed. Output files are dated with the "
                       "time they were de-identified.").grid(
            row=r, column=0, columnspan=3, sticky="w", pady=(8, 0))

        # Action row
        act = ttk.Frame(self)
        act.grid(row=8, column=0, sticky="ew", pady=(16, 0))
        act.columnconfigure(0, weight=1)
        self.l_status = ttk.Label(act, text="", style="Muted.TLabel")
        self.l_status.grid(row=0, column=0, sticky="w")
        self.progress = ttk.Progressbar(act, mode="determinate", length=200)
        self.b_run = ttk.Button(act, text="De-identify", style="Accent.TButton",
                                command=self._start, width=14)
        self.b_run.grid(row=0, column=2, sticky="e")

        ttk.Separator(self).grid(row=9, column=0, sticky="ew", pady=(14, 6))
        ttk.Label(self, text=CREDIT, style="Muted.TLabel").grid(
            row=10, column=0, sticky="w")

        self._inputs = [self.e_folder, self.b_browse, self.s_recursive, self.e_subject,
                        self.date,
                        self.k_copy, self.k_sex, self.k_age, self.k_annot]

    # --- behaviour ----------------------------------------------------------

    def _gather_options(self) -> Options:
        return Options(subject_id=self.v_subject.get(), target_date=self._date(),
                       date_mode="fixed",   # only the date changes; time is kept
                       keep_sex=self.v_sex.get(), keep_age=self.v_age.get(),
                       remove_annotations=self.v_annot.get(),
                       make_copy=self.v_copy.get(), recursive=self.v_recursive.get())

    def _date(self) -> date:
        try:
            return self.date.get()
        except ValueError:
            return DEFAULT_DATE   # only used for counting files; _start re-checks

    def _check_date(self) -> bool:
        try:
            self.date.get()
        except ValueError as e:
            self._note(self.l_date, str(e), error=True)
            return False
        self._note(self.l_date, DATE_HINT)
        return True

    def _browse(self) -> None:
        folder = filedialog.askdirectory(parent=self.root, title="Folder with EDF files")
        if folder:
            self.v_folder.set(str(Path(folder)))

    def _schedule_count(self) -> None:
        if self._count_job:
            self.after_cancel(self._count_job)
        self._count_job = self.after(300, self._count)

    def _count(self) -> list[Path] | None:
        self._count_job = None
        folder = self.v_folder.get().strip()
        if not folder:
            self._note(self.l_count, "No folder selected", False)
            return None
        p = Path(folder)
        if not p.is_dir():
            self._note(self.l_count, "Folder not found", True)
            return None
        try:
            files = find_edf_files(p, self._gather_options())
        except OSError as e:
            self._note(self.l_count, str(e), True)
            return None
        n = len(files)
        self._note(self.l_count,
                   f"{n} EDF file{'s' if n != 1 else ''} found" if n else "No EDF files found",
                   error=not n)
        return files

    def _check_subject(self) -> bool:
        try:
            validate_subject_id(self.v_subject.get())
        except ValueError as e:
            self._note(self.l_subject, str(e), error=True)
            return False
        self._note(self.l_subject, f"Optional. Plain letters, digits and symbols, "
                                   f"up to {MAX_SUBJECT_ID_LEN} characters.")
        return True

    def _set_busy(self, busy: bool) -> None:
        for w in self._inputs:
            w.state(["disabled"] if busy else ["!disabled"])
        self.b_run.state(["disabled"] if busy else ["!disabled"])
        if busy:
            self.progress.grid(row=0, column=1, padx=(0, 12))
        else:
            self.progress.grid_remove()

    def _start(self) -> None:
        if not self._check_subject():
            self.e_subject.focus_set()
            return
        if not self._check_date():
            self.date.entry.focus_set()
            return
        files = self._count()
        if not files:
            messagebox.showwarning(APP_NAME, "Choose a folder that contains EDF files.",
                                   parent=self.root)
            return
        opts = self._gather_options()
        if not opts.make_copy:
            ok = messagebox.askyesno(
                APP_NAME,
                f"This will permanently overwrite {len(files)} original "
                f"file{'s' if len(files) != 1 else ''}.\n\nTick “Create a "
                "de-identified copy” to keep the originals instead.\n\nContinue?",
                icon="warning", default="no", parent=self.root)
            if not ok:
                return
        self._set_busy(True)
        self.progress.configure(maximum=len(files), value=0)
        folder = self.v_folder.get().strip()

        def work():
            try:
                res = run_batch(folder, opts, progress=lambda i, n, name:
                                self.queue.put(("progress", i, n, name)), files=files)
                self.queue.put(("done", res))
            except Exception as e:  # never leave the GUI stuck
                self.queue.put(("error", str(e)))

        self.worker = threading.Thread(target=work, daemon=True)
        self.worker.start()
        self.after(50, self._poll)

    def _poll(self) -> None:
        try:
            while True:
                msg = self.queue.get_nowait()
                if msg[0] == "progress":
                    _, i, n, name = msg
                    self.progress.configure(value=i, maximum=max(n, 1))
                    self.l_status.configure(text=f"{i}/{n}  {name}")
                elif msg[0] == "done":
                    self._finish(msg[1])
                    return
                elif msg[0] == "error":
                    self._set_busy(False)
                    self.l_status.configure(text="")
                    messagebox.showerror(APP_NAME, msg[1], parent=self.root)
                    return
        except queue.Empty:
            pass
        self.after(50, self._poll)

    def _finish(self, res: BatchResult) -> None:
        self._set_busy(False)
        self.worker = None
        if res.aborted:
            self.l_status.configure(text="Nothing was changed")
            messagebox.showerror(APP_NAME, res.aborted + "\n\nNothing was changed.",
                                 parent=self.root)
            return
        ok, bad = res.ok, res.failed
        self.l_status.configure(text=f"{len(ok)} done" + (f", {len(bad)} failed" if bad else ""))
        kept = [f for f in ok if f.annotations_found and not f.annotations_removed]
        lines = [f"{len(ok)} file{'s' if len(ok) != 1 else ''} de-identified."]
        if kept:
            lines.append(f"\n{len(kept)} file(s) contain EDF+ annotations "
                         f"({sum(f.annotations_found for f in kept)} in total), kept "
                         "unchanged. If they were typed by hand, check them for names "
                         "before sharing.")
        removed = sum(f.annotations_removed for f in ok)
        if removed:
            lines.append(f"\n{removed} EDF+ annotation(s) removed.")
        warned = [f for f in ok if f.warnings]
        if warned:
            lines.append(f"\n{len(warned)} file(s) were de-identified, but:")
            lines += [f"• {f.source.name}: {w}" for f in warned[:6] for w in f.warnings]
        if bad:
            lines.append(f"\n{len(bad)} file(s) were skipped and left unchanged:")
            lines += [f"• {f.source.name}: {f.error}" for f in bad[:12]]
            if len(bad) > 12:
                lines.append(f"…and {len(bad) - 12} more")
        (messagebox.showwarning if bad else messagebox.showinfo)(
            APP_NAME, "\n".join(lines), parent=self.root)
        self._count()

    def on_close(self) -> None:
        if self.worker and self.worker.is_alive():
            messagebox.showinfo(APP_NAME, "Please wait until the current files are "
                                "finished, so no file is left half-written.",
                                parent=self.root)
            return
        self.root.destroy()


def main() -> None:
    _enable_hidpi()
    root = tk.Tk()
    root.title(APP_NAME)
    _set_icon(root)
    app = App(root)
    root.protocol("WM_DELETE_WINDOW", app.on_close)
    root.update_idletasks()
    root.minsize(max(root.winfo_reqwidth(), 600), root.winfo_reqheight())
    root.resizable(True, False)
    root.mainloop()


if __name__ == "__main__":
    main()
