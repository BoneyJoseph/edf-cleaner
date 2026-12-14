"""Annotation editor window (one recording at a time), Dicom Cleaner look."""

from __future__ import annotations

import csv
import io
import os
import queue
import threading
import tkinter as tk
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from . import APP_NAME, storage
from .annotations import Annotation, AnnotationDoc, AnnotationError, clean_text
from .theme import Theme
from .widgets import Spinner, Tooltip

COLUMNS = ("clock", "elapsed", "duration", "text")
HEADINGS = {"clock": "Clock time", "elapsed": "From start", "duration": "Duration",
            "text": "Annotation"}


# --- time helpers --------------------------------------------------------------

def _format_ticks(ticks, scale, digits, width=1):
    whole, fraction = divmod(ticks, scale)
    hours, seconds = divmod(whole, 3600)
    minutes, seconds = divmod(seconds, 60)
    return f"{hours:0{width}d}:{minutes:02d}:{seconds:02d}.{fraction:0{digits}d}"


def fmt_elapsed(sec: Decimal, digits=3) -> str:
    scale = 10 ** digits
    ticks = int((sec * scale).to_integral_value())
    sign = "-" if ticks < 0 else ""
    return sign + _format_ticks(abs(ticks), scale, digits)


def fmt_duration(d: Decimal | None) -> str:
    if d is None:
        return ""
    text = f"{d:f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return f"{text} s"


def start_of_day_seconds(doc: AnnotationDoc) -> Decimal:
    st = doc.start
    return Decimal(st.hour * 3600 + st.minute * 60 + st.second)


def fmt_clock(doc: AnnotationDoc, onset: Decimal) -> str:
    if doc.start is None:
        return ""
    t = start_of_day_seconds(doc) + onset
    digits = doc.display_digits
    scale = 10 ** digits
    day, ticks = divmod(int((t * scale).to_integral_value()), 86400 * scale)
    return f"Day {day + 1}  " + _format_ticks(ticks, scale, digits, width=2)


def parse_time(text: str) -> Decimal:
    """'HH:MM', 'HH:MM:SS' or 'HH:MM:SS.sss' -> seconds."""
    parts = text.strip().split(":")
    if len(parts) not in (2, 3):
        raise ValueError
    h, m = int(parts[0]), int(parts[1])
    s = Decimal(parts[2]) if len(parts) == 3 else Decimal(0)
    if not (s.is_finite() and 0 <= m < 60 and 0 <= s < 60 and h >= 0):
        raise ValueError
    return Decimal(h * 3600 + m * 60) + s


# --- add / edit dialog --------------------------------------------------------

class AnnotationDialog(tk.Toplevel):
    """Text, onset (day + clock time), offset or duration."""

    def __init__(self, master, theme: Theme, doc: AnnotationDoc,
                 initial: Annotation | None, title: str):
        super().__init__(master)
        self.theme, self.doc, self.result = theme, doc, None
        u = theme.u
        self.title(title)
        self.configure(background="#F4F4F3")
        self.transient(master)
        self.resizable(False, False)
        self.clock_mode = doc.start is not None
        self._linking = False

        body = ttk.Frame(self, padding=(u(14), u(12)))
        body.grid(sticky="nsew")
        card = ttk.Frame(body, style="Card.TFrame", padding=(u(14), u(12)))
        card.grid(row=0, column=0, sticky="ew")
        card.columnconfigure(1, weight=1)

        self.v_text = tk.StringVar(value=initial.text if initial else "")
        self.v_on_day, self.v_on_time = tk.StringVar(), tk.StringVar()
        self.v_off_day, self.v_off_time = tk.StringVar(), tk.StringVar()
        self.v_dur = tk.StringVar()

        def label(text, row):
            ttk.Label(card, text=text, style="Card.TLabel").grid(
                row=row, column=0, sticky="w", padx=(0, u(12)), pady=u(4))

        label("Annotation", 0)
        self.e_text = ttk.Entry(card, textvariable=self.v_text, width=46)
        self.e_text.grid(row=0, column=1, columnspan=3, sticky="ew", pady=u(4))

        days = self._days()
        if self.clock_mode:
            def point(row, v_day, v_time):
                box = ttk.Frame(card, style="Inner.TFrame")
                box.grid(row=row, column=1, columnspan=3, sticky="w", pady=u(4))
                c = ttk.Combobox(box, textvariable=v_day, values=days, state="readonly",
                                 width=18)
                c.grid(row=0, column=0)
                e = ttk.Entry(box, textvariable=v_time, width=17)
                e.grid(row=0, column=1, padx=(u(8), 0))
                return c, e

            label("Onset", 1)
            self.c_on_day, self.e_on = point(1, self.v_on_day, self.v_on_time)
            label("Offset", 2)
            self.c_off_day, self.e_off = point(2, self.v_off_day, self.v_off_time)
            hint = "Clock time HH:MM:SS.sss. Leave Offset and Duration empty for a single time point."
        else:
            label("Onset (from start)", 1)
            self.e_on = ttk.Entry(card, textvariable=self.v_on_time, width=17)
            self.e_on.grid(row=1, column=1, sticky="w", pady=u(4))
            label("Offset (from start)", 2)
            self.e_off = ttk.Entry(card, textvariable=self.v_off_time, width=17)
            self.e_off.grid(row=2, column=1, sticky="w", pady=u(4))
            hint = "H:MM:SS.sss from the start. Leave Offset and Duration empty for a single time point."
        label("Duration (s)", 3)
        self.e_dur = ttk.Entry(card, textvariable=self.v_dur, width=14)
        self.e_dur.grid(row=3, column=1, sticky="w", pady=u(4))
        if self.doc.display_digits == 6:
            hint = hint.replace("SS.sss", "SS.ssssss")
        ttk.Label(card, text=hint, style="CardHint.TLabel").grid(
            row=4, column=1, columnspan=3, sticky="w", pady=(u(4), 0))
        self.l_err = ttk.Label(card, text="", style="CardError.TLabel")
        self.l_err.grid(row=5, column=1, columnspan=3, sticky="w", pady=(u(2), 0))

        buttons = ttk.Frame(body)
        buttons.grid(row=1, column=0, sticky="e", pady=(u(12), 0))
        ttk.Button(buttons, text="Cancel", command=self.destroy).grid(row=0, column=0,
                                                                      padx=(0, u(8)))
        ttk.Button(buttons, text="OK", style="Accent.TButton", width=8,
                   command=self._ok).grid(row=0, column=1)

        # initial values
        onset = initial.onset if initial else Decimal(0)
        self._set_point(onset, self.v_on_day, self.v_on_time)
        if initial and initial.duration is not None:
            self._set_point(onset + initial.duration, self.v_off_day, self.v_off_time)
            self.v_dur.set(fmt_duration(initial.duration).replace(" s", ""))
        elif self.clock_mode:
            self.v_off_day.set(self.v_on_day.get())
        self.initial = initial
        self._initial_fields = self._fields()      # to tell whether times were changed
        for v in (self.v_on_day, self.v_on_time, self.v_off_day, self.v_off_time):
            v.trace_add("write", lambda *_: self._offset_changed())
        self.v_dur.trace_add("write", lambda *_: self._duration_changed())

        self.protocol("WM_DELETE_WINDOW", self.destroy)
        self.update_idletasks()
        x = master.winfo_rootx() + (master.winfo_width() - self.winfo_reqwidth()) // 2
        y = master.winfo_rooty() + u(60)
        self.geometry(f"+{max(0, x)}+{max(0, y)}")
        self.e_text.focus_set()
        self.grab_set()

    # ---- conversions between the fields and seconds from start
    def _days(self) -> list[str]:
        if not self.clock_mode:
            return []
        first = self.doc.start.date()
        span = start_of_day_seconds(self.doc) + self.doc.length
        scale = 10 ** self.doc.display_digits
        n = max(1, int((span * scale).to_integral_value()) // (86400 * scale) + 1)
        return [f"Day {i + 1} · {(first + timedelta(days=i)).isoformat()}" for i in range(n)]

    def _set_point(self, sec: Decimal, v_day: tk.StringVar, v_time: tk.StringVar) -> None:
        if self.clock_mode:
            text = fmt_clock(self.doc, sec)                 # "Day N  HH:MM:SS.sss"
            day, clock = text.split("  ")
            idx = int(day.split()[1]) - 1
            days = self._days()
            v_day.set(days[max(0, min(idx, len(days) - 1))])
            v_time.set(clock)
        else:
            v_time.set(fmt_elapsed(sec, self.doc.display_digits))

    def _get_point(self, v_day: tk.StringVar, v_time: tk.StringVar) -> Decimal | None:
        text = v_time.get().strip()
        if not text:
            return None
        t = parse_time(text)
        if not self.clock_mode:
            return t
        day = int(v_day.get().split()[1]) - 1 if v_day.get() else 0
        return Decimal(day * 86400) + t - start_of_day_seconds(self.doc)

    def _fields(self) -> tuple:
        return (self.v_on_day.get(), self.v_on_time.get().strip(), self.v_off_day.get(),
                self.v_off_time.get().strip(), self.v_dur.get().strip())

    def _next_day(self, v_day: tk.StringVar) -> bool:
        """Move a day picker one day on (for an offset after midnight)."""
        days = self._days()
        if v_day.get() in days and days.index(v_day.get()) + 1 < len(days):
            v_day.set(days[days.index(v_day.get()) + 1])
            return True
        return False

    def _offset_changed(self) -> None:
        if self._linking:
            return
        try:
            on = self._get_point(self.v_on_day, self.v_on_time)
            off = self._get_point(self.v_off_day, self.v_off_time)
        except (ValueError, InvalidOperation, IndexError):
            return
        self._linking = True
        if (on is not None and off is not None and off < on and self.clock_mode
                and self.v_off_day.get() == self.v_on_day.get()
                and self._next_day(self.v_off_day)):
            off += 86400                     # e.g. onset 23:58, offset 00:02 -> next day
        if on is not None and off is not None:
            self.v_dur.set(fmt_duration(off - on).replace(" s", ""))
        elif off is None:
            self.v_dur.set("")
        self._linking = False

    def _duration_changed(self) -> None:
        if self._linking:
            return
        try:
            on = self._get_point(self.v_on_day, self.v_on_time)
            text = self.v_dur.get().strip()
            dur = Decimal(text) if text else None
            if dur is not None and (not dur.is_finite() or abs(dur.adjusted()) > 24):
                return
        except (ValueError, InvalidOperation, IndexError):
            return
        self._linking = True
        if on is not None and dur is not None:
            self._set_point(on + dur, self.v_off_day, self.v_off_time)
        elif dur is None:
            self.v_off_time.set("")
        self._linking = False

    def _ok(self) -> None:
        try:
            text = clean_text(self.v_text.get())
            on = self._get_point(self.v_on_day, self.v_on_time)
            if on is None:
                raise AnnotationError("Enter the onset time.")
            dtext = self.v_dur.get().strip()
            dur = Decimal(dtext) if dtext else None
            off = self._get_point(self.v_off_day, self.v_off_time)
            if dur is None and off is not None:
                dur = off - on
            orig = None
            if self.initial is not None:
                orig = (self.initial.onset, self.initial.duration)
                if self._fields() == self._initial_fields:
                    on, dur = orig           # times untouched: keep them exactly
            record = (self.initial.original_record if orig and orig[0] == on else None)
            ann = Annotation(on, dur, text, orig_times=orig, original_record=record)
            self.doc.validate(ann)
        except AnnotationError as e:      # checked first: it is also a ValueError
            self.l_err.configure(text=str(e))
            return
        except (ValueError, InvalidOperation, IndexError):
            self.l_err.configure(text="Use HH:MM:SS.sss for times and seconds for the duration.")
            return
        self.result = ann
        self.destroy()


# --- editor window ---------------------------------------------------------------

class AnnotationEditor(tk.Toplevel):
    def __init__(self, master, theme: Theme, doc: AnnotationDoc, on_saved=None):
        super().__init__(master)
        self.theme, self.doc, self.on_saved = theme, doc, on_saved
        u = theme.u
        self.title(f"Annotations · {doc.path.name}")
        self.configure(background="#F4F4F3")
        self.work: list[Annotation] = list(doc.annotations)
        self.dirty = bool(doc.unreadable_records)   # unreadable data -> saving cleans it
        self.sort_col, self.sort_rev = "elapsed", False
        self.rows: dict[str, Annotation] = {}
        self.queue: queue.Queue = queue.Queue()
        self.saving = False
        self._filter_job = self._page_job = None
        self._values = {}

        frame = ttk.Frame(self, padding=(u(12), u(10), u(12), u(4)))
        frame.grid(sticky="nsew")
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(1, weight=1)

        # header
        head = ttk.Frame(frame)
        head.grid(row=0, column=0, sticky="ew", pady=(0, u(10)))
        head.columnconfigure(1, weight=1)
        ttk.Label(head, text="Annotations", style="Title.TLabel").grid(row=0, column=0, sticky="w")
        rates = doc.sample_rates
        frequency = (f"{rates[0]:f} Hz" if len(rates) == 1 else
                     f"{rates[0]:f}–{rates[-1]:f} Hz")
        channels = doc.header.ns - len(doc.header.annotation_signals)
        info = [doc.path.name, f"{channels} ch", frequency]
        if doc.start is not None:
            info.append(f"starts {doc.start:%Y-%m-%d %H:%M:%S}")
        info.append(f"{fmt_elapsed(doc.length).split('.')[0]} long")
        ttk.Label(head, text="  ·  ".join(info), style="Status.TLabel").grid(
            row=0, column=1, sticky="e")

        # table card
        card = ttk.Frame(frame, style="Card.TFrame", padding=(u(14), u(12)))
        card.grid(row=1, column=0, sticky="nsew")
        card.columnconfigure(0, weight=1)
        card.rowconfigure(1, weight=1)
        top = ttk.Frame(card, style="Inner.TFrame")
        top.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, u(8)))
        top.columnconfigure(1, weight=1)
        ttk.Label(top, text="Filter", style="Card.TLabel").grid(row=0, column=0, padx=(0, u(8)))
        self.v_filter = tk.StringVar()
        self.e_filter = ttk.Entry(top, textvariable=self.v_filter, width=34)
        self.e_filter.grid(row=0, column=1, sticky="w")
        self.l_count = ttk.Label(top, text="", style="CardMuted.TLabel")
        self.l_count.grid(row=0, column=2, sticky="e")

        self.tree = ttk.Treeview(card, columns=COLUMNS, show="headings",
                                 selectmode="extended", height=14)
        widths = {"clock": 170, "elapsed": 120, "duration": 90, "text": 360}
        if doc.display_digits == 6:
            widths.update(clock=205, elapsed=153, text=292)
        for c in COLUMNS:
            self.tree.heading(c, text=HEADINGS[c], command=lambda c=c: self._sort_by(c),
                              anchor="w" if c in ("text", "clock") else "e")
            self.tree.column(c, width=u(widths[c]), stretch=(c == "text"),
                             anchor="w" if c in ("text", "clock") else "e")
        self.tree.grid(row=1, column=0, sticky="nsew")
        sb = ttk.Scrollbar(card, orient="vertical", command=self.tree.yview)
        sb.grid(row=1, column=1, sticky="ns")
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.bind("<<TreeviewSelect>>", lambda e: self._update_state())
        self.tree.bind("<Double-1>", lambda e: self._edit())
        self.l_note = ttk.Label(card, text="", style="CardHint.TLabel")
        self.l_note.grid(row=2, column=0, columnspan=2, sticky="w", pady=(u(8), 0))
        card.bind("<Configure>", lambda e: self.l_note.configure(
            wraplength=max(u(200), e.width - u(30))), add="+")

        # command row
        t = theme

        def icon(kind):
            return (t.icon(kind), "disabled", t.icon(kind, "muted"))

        cmd = ttk.Frame(frame)
        cmd.grid(row=2, column=0, sticky="ew", pady=(u(12), 0))
        cmd.columnconfigure(4, weight=1)
        self.b_add = ttk.Button(cmd, text="Add…", image=icon("plus"), compound="left",
                                command=self._add)
        self.b_edit = ttk.Button(cmd, text="Edit…", image=icon("edit"), compound="left",
                                 command=self._edit)
        self.b_delete = ttk.Button(cmd, text="Delete", image=icon("remove"), compound="left",
                                   command=self._delete)
        self.b_all = ttk.Button(cmd, text="Select all shown", image=icon("select"),
                                compound="left", command=self._select_all)
        for i, b in enumerate((self.b_add, self.b_edit, self.b_delete, self.b_all)):
            b.grid(row=0, column=i, padx=(0, u(8)))
        self.b_export = ttk.Button(cmd, text="Export CSV…", image=icon("export"),
                                   compound="left", command=self._export)
        self.b_export.grid(row=0, column=5, sticky="e")

        # footer: status left, Revert / Save right
        foot = ttk.Frame(frame)
        foot.grid(row=3, column=0, sticky="ew", pady=(u(12), u(6)))
        foot.columnconfigure(1, weight=1)
        self.spinner = Spinner(foot, size=u(18))
        self.l_status = ttk.Label(foot, text="", style="Status.TLabel", width=1)
        self.l_status.grid(row=0, column=1, sticky="ew")
        self.b_revert = ttk.Button(foot, text="Revert", command=self._revert)
        self.b_revert.grid(row=0, column=2, padx=(u(8), u(8)))
        self.b_save = ttk.Button(foot, text="Save", image=(t.icon("clean", "white"), "disabled",
                                 t.icon("clean", "muted")), compound="left",
                                 style="Accent.TButton", command=self._save)
        self.b_save.grid(row=0, column=3)
        Tooltip(self.b_revert, "Discard all unsaved changes")

        self.v_filter.trace_add("write", lambda *_: self._filter_changed())
        self.protocol("WM_DELETE_WINDOW", self._close)
        self.minsize(u(780), u(520))
        self.geometry(f"{u(860)}x{u(620)}")
        self._update_state()
        self.l_status.configure(text="Loading the list…")
        # fill the table once the window is on screen: Tk inserts rows into a
        # visible table many times faster (20,000 rows: ~0.2 s instead of ~3 s)
        self.after(30, self._first_fill)

    def _first_fill(self) -> None:
        self.update_idletasks()
        self._refresh()

    # ---- table
    def _key(self, a: Annotation):
        if self.sort_col == "text":
            return (a.text.lower(), a.onset)
        if self.sort_col == "duration":
            return (Decimal(-1) if a.duration is None else a.duration, a.onset)
        return (a.onset, a.text.lower())

    def _filter_changed(self):
        if self._filter_job:
            self.after_cancel(self._filter_job)
            self._filter_job = None
        if len(self.work) < 500:
            self._refresh()
        else:
            self._filter_job = self.after(150, self._refresh)
            self._update_state()

    def _sort_by(self, col: str) -> None:
        if self.saving:
            return
        if self.sort_col == col or (col == "clock" and self.sort_col == "elapsed") \
                or (col == "elapsed" and self.sort_col == "clock"):
            self.sort_rev = not self.sort_rev
        else:
            self.sort_rev = False
        self.sort_col = col
        self._refresh()

    def _refresh(self, keep_selection: set[int] | None = None) -> None:
        for job in (self._filter_job, self._page_job):
            if job:
                self.after_cancel(job)
        self._filter_job = self._page_job = None
        q = self.v_filter.get().strip().lower()
        shown = [a for a in self.work if q in a.text.lower()] if q else list(self.work)
        shown.sort(key=self._key, reverse=self.sort_rev)
        self.tree.delete(*self.tree.get_children())
        self.rows.clear()
        def page(start=0):
            self._page_job = None
            for a in shown[start:start + 400]:
                key = (a.onset, a.duration)
                values = self._values.get(key)
                if values is None:
                    values = (fmt_clock(self.doc, a.onset), fmt_elapsed(a.onset, self.doc.display_digits),
                              fmt_duration(a.duration))
                    if len(self._values) < 50000:
                        self._values[key] = values
                iid = self.tree.insert("", "end", values=(*values, a.text))
                self.rows[iid] = a
                if keep_selection and id(a) in keep_selection:
                    self.tree.selection_add(iid)
            if start + 400 < len(shown):
                self._page_job = self.after(1, page, start + 400)
            self._update_state()

        page()
        for c in COLUMNS:
            arrow = ""
            active = self.sort_col == c or (c == "clock" and self.sort_col == "elapsed")
            if active and (c != "clock" or self.doc.start is not None):
                arrow = "  ▼" if self.sort_rev else "  ▲"
            self.tree.heading(c, text=HEADINGS[c] + arrow)
        self._update_state()

    def _selected(self) -> list[Annotation]:
        return [self.rows[i] for i in self.tree.selection() if i in self.rows]

    def _update_state(self) -> None:
        n_sel = len(self.tree.selection())
        shown = len(self.rows)
        total = len(self.work)
        txt = f"{shown:,} of {total:,} shown" if shown != total else f"{total:,} annotations"
        if n_sel:
            txt += f" · {n_sel:,} selected"
        self.l_count.configure(text=txt)
        busy = self.saving
        for b in (self.b_add, self.b_all, self.b_export, self.e_filter):
            b.state(["disabled"] if busy else ["!disabled"])
        if self._filter_job or self._page_job:
            self.b_all.state(["disabled"])
            busy = True
        self.b_edit.state(["!disabled"] if n_sel == 1 and not busy else ["disabled"])
        self.b_delete.state(["!disabled"] if n_sel and not busy else ["disabled"])
        self.b_save.state(["!disabled"] if self.dirty and not busy else ["disabled"])
        self.b_revert.state(["!disabled"] if self.dirty and not busy else ["disabled"])
        if not busy:
            self.l_status.configure(text=("Unsaved changes" if self.dirty else "No changes"))

        notes = []
        if self.doc.unreadable_records:
            n = self.doc.unreadable_records
            notes.append(f"Unreadable annotation data in {n:,} record{'s' if n != 1 else ''} "
                         "will be removed when you save. EEG data is not affected.")
        if not self.doc.in_place_ok:
            notes.append(self.doc.note + " Saving rewrites the whole file and adds or "
                         "rebuilds the annotation channel.")
        self.l_note.configure(text="  ".join(notes),
                              style="CardError.TLabel" if self.doc.unreadable_records
                              else "CardHint.TLabel")

    # ---- actions
    def _mark(self) -> None:
        self.dirty = True

    def _add(self) -> None:
        dlg = AnnotationDialog(self, self.theme, self.doc, None, "Add annotation")
        self.wait_window(dlg)
        if dlg.result:
            self.work.append(dlg.result)
            self._mark()
            self._refresh(keep_selection={id(dlg.result)})

    def _edit(self) -> None:
        if self.saving or self._filter_job or self._page_job:
            return
        sel = self._selected()
        if len(sel) != 1:
            return
        old = sel[0]
        dlg = AnnotationDialog(self, self.theme, self.doc, old, "Edit annotation")
        self.wait_window(dlg)
        new = dlg.result
        if new and new.signature() != old.signature():
            self.work[self.work.index(old)] = new        # stored as new; old one removed
            self._mark()
            self._refresh(keep_selection={id(new)})

    def _delete(self) -> None:
        sel = self._selected()
        if not sel:
            return
        if len(sel) > 1 and not messagebox.askyesno(
                APP_NAME, f"Delete {len(sel):,} annotations?", parent=self):
            return
        gone = {id(a) for a in sel}
        self.work = [a for a in self.work if id(a) not in gone]
        self._mark()
        self._refresh()

    def _select_all(self) -> None:
        if self.saving or self._filter_job or self._page_job:
            return
        self.tree.selection_set(self.tree.get_children())

    def _revert(self) -> None:
        if self.dirty and not messagebox.askyesno(
                APP_NAME, "Discard all unsaved changes?", parent=self, default="no"):
            return
        self._reload()

    def _reload(self) -> None:
        if self.saving:
            return
        path = self.doc.path
        self._background("Reloading…", "reload", lambda: AnnotationDoc.load(path))

    def _export(self) -> None:
        name = filedialog.asksaveasfilename(
            parent=self, title="Export annotations", defaultextension=".csv",
            initialdir=str(self.doc.path.parent),
            initialfile=f"{self.doc.path.stem}_annotations.csv",
            filetypes=[("CSV", "*.csv")])
        if not name:
            return
        rows = sorted(self.work, key=lambda a: a.onset)
        try:
            dst = Path(name)
            if (dst.suffix.lower() != ".csv" or dst.is_symlink()
                    or dst.resolve() == self.doc.path.resolve()
                    or (dst.exists() and dst.samefile(self.doc.path))):
                raise OSError("Choose a separate CSV file, away from the recording.")
            prior = dst.stat() if dst.exists() else None
            with storage.temporary_sibling(dst) as (tmp, raw):
                f = io.TextIOWrapper(raw, newline="", encoding="utf-8-sig")
                w = csv.writer(f)
                w.writerow(["clock_time", "seconds_from_start", "duration_s", "annotation"])
                for a in rows:
                    w.writerow([fmt_clock(self.doc, a.onset).replace("  ", " "), f"{a.onset:f}",
                                "" if a.duration is None else f"{a.duration:f}", a.text])
                f.flush()
                storage.sync(raw)
                f.close()
                if prior is None:
                    storage.publish_copy(tmp, dst)
                elif os.path.samestat(prior, dst.lstat()) and not dst.samefile(self.doc.path):
                    os.replace(tmp, dst)
                else:
                    raise OSError("Export destination changed. Select another file.")
        except (OSError, ValueError) as e:
            self.l_status.configure(text="Not exported")
            messagebox.showerror(APP_NAME, f"The annotations could not be exported:\n\n{e}",
                                 parent=self)
            return
        self.l_status.configure(text=f"Exported {len(rows):,} annotations")

    def _save(self) -> None:
        if not self.dirty or self.saving:
            return
        doc, work = self.doc, tuple(self.work)

        def confirm(mode):
            # Worker holds an immutable snapshot and one plan while Tk asks.
            reply = queue.Queue(maxsize=1)
            self.queue.put(("confirm", (mode, reply)))
            return reply.get()

        self._background("Checking edits…", "ok", lambda: doc.save(work, confirm=confirm))

    def _background(self, message, kind, action):
        self.saving = True
        self._update_state()
        self.spinner.grid(row=0, column=0, padx=(0, self.theme.u(10)))
        self.spinner.start()
        self.l_status.configure(text=message)

        def run():
            try:
                self.queue.put((kind, action()))
            except Exception as e:
                self.queue.put(("error", (kind, str(e))))
        threading.Thread(target=run, daemon=True).start()
        self.after(50, self._poll)

    def _confirm(self, mode):
        extra = ("\n\nUnreadable annotation data will be removed."
                 if self.doc.unreadable_records else "")
        if mode == "rewrite":
            size_mb = self.doc.header.file_size / 1e6
            prompt = (f"The entire recording ({size_mb:,.0f} MB) needs a new or larger "
                      "annotation channel. Save a verified replacement in this folder?")
        else:
            prompt = (f"Save the edits to {self.doc.path.name}?\n\n"
                      "Only the changed annotation blocks will be written and checked.")
        return messagebox.askyesno(APP_NAME, prompt + extra, icon="warning",
                                   default="no", parent=self)

    def _poll(self) -> None:
        try:
            kind, value = self.queue.get_nowait()
        except queue.Empty:
            self.after(50, self._poll)
            return
        if kind == "confirm":
            mode, reply = value
            accepted = False
            try:
                accepted = self._confirm(mode)
            finally:
                reply.put(accepted)
            self.l_status.configure(text="Rewriting…" if mode == "rewrite" else "Saving…")
            self.after(50, self._poll)
            return
        self.saving = False
        self.spinner.stop()
        self.spinner.grid_remove()
        if kind == "error":
            task, error = value
            self._update_state()
            verb = "reloaded" if task == "reload" else "saved"
            self.l_status.configure(text=f"Not {verb}")
            messagebox.showerror(APP_NAME, f"The annotations could not be {verb}.\n\n{error}",
                                 parent=self)
            return
        if value == "cancelled":
            self._update_state()
            return
        if kind == "reload":
            self.doc = value
            self._values.clear()
        self.work = list(self.doc.annotations)
        self.dirty = bool(self.doc.unreadable_records)
        self._refresh()
        if kind == "ok":
            self.l_status.configure(text="Saved" + (" (file rewritten)" if value == "rewrite" else ""))
            if self.on_saved:
                self.on_saved()

    def _close(self) -> None:
        if self.saving:
            return
        if self.dirty:
            answer = messagebox.askyesnocancel(APP_NAME, "Save changes before closing?",
                                               parent=self)
            if answer is None:
                return
            if answer:
                self._save()
                self._close_when_saved()
                return
        self.destroy()

    def _close_when_saved(self) -> None:
        if self.saving:
            self.after(100, self._close_when_saved)
        elif not self.dirty:
            self.destroy()
