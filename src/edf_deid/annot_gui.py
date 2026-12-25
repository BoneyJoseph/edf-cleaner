"""Annotation editor for a single recording."""

from __future__ import annotations

import csv
import io
import os
import queue
import re
import stat
import threading
import tkinter as tk
from concurrent.futures import CancelledError
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from . import APP_NAME, storage
from .annotations import Annotation, AnnotationDoc, AnnotationError, clean_text
from .theme import PALE, Theme
from .timing import EXACT, MAX_NUMBER_BYTES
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
    ticks = int(EXACT.multiply(sec, scale).to_integral_value())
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


def fmt_clock(doc: AnnotationDoc, onset: Decimal, digits=None) -> str:
    if doc.start is None:
        return ""
    t = EXACT.add(start_of_day_seconds(doc), onset)
    digits = digits or doc.display_digits
    scale = 10 ** digits
    day, ticks = divmod(int(EXACT.multiply(t, scale).to_integral_value()), 86400 * scale)
    return f"Day {day + 1}  " + _format_ticks(ticks, scale, digits, width=2)


def parse_time(text: str) -> Decimal:
    """Accept plain HH:MM or HH:MM:SS, optionally with fractional seconds."""
    match = re.fullmatch(r"([0-9]{1,64}):([0-9]{1,2})(?::([0-9]{1,2}(?:\.[0-9]{1,64})?))?",
                         text.strip())
    if not match:
        raise ValueError
    h, m = int(match[1]), int(match[2])
    sec = Decimal(match[3] or "0")
    if m >= 60 or sec >= 60:
        raise ValueError
    return EXACT.add(h * 3600 + m * 60, sec)


def _duration(text: str) -> Decimal | None:
    if not text:
        return None
    # A huge exponent or a special Decimal value must never reach formatting.
    if not re.fullmatch(r"-?(?:[0-9]{1,64}(?:\.[0-9]{0,64})?|\.[0-9]{1,64})", text):
        raise ValueError
    return Decimal(text)


# --- add / edit dialog --------------------------------------------------------

class AnnotationDialog(tk.Toplevel):
    """Text, onset (day + clock time), offset or duration."""

    def __init__(self, master, theme: Theme, doc: AnnotationDoc,
                 initial: Annotation | None, title: str):
        super().__init__(master)
        self.theme, self.doc, self.result = theme, doc, None
        u = theme.u
        self.title(title)
        self.configure(background=PALE)
        self.transient(master)
        self.resizable(False, False)
        self.clock_mode = doc.start is not None
        self._linking = self._auto_day = self._by_duration = False
        self.initial = initial
        self.days = self._days()
        # For a long interrupted recording or an outlying vendor event, use
        # elapsed fields instead of allocating or silently clamping calendar days.
        self.clock_mode = bool(self.days) and (not initial or (
            initial.onset >= 0 and EXACT.add(initial.onset, initial.duration or 0) <= doc.length))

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

        if self.clock_mode:
            def point(row, v_day, v_time):
                box = ttk.Frame(card, style="Inner.TFrame")
                box.grid(row=row, column=1, columnspan=3, sticky="w", pady=u(4))
                c = ttk.Combobox(box, textvariable=v_day, values=self.days, state="readonly",
                                 width=23)
                c.grid(row=0, column=0)
                e = ttk.Entry(box, textvariable=v_time, width=20)
                e.grid(row=0, column=1, padx=(u(8), 0))
                return c, e

            label("Onset", 1)
            self.c_on_day, self.e_on = point(1, self.v_on_day, self.v_on_time)
            label("Offset", 2)
            self.c_off_day, self.e_off = point(2, self.v_off_day, self.v_off_time)
            hint = "Clock time HH:MM:SS.sss. Leave Offset and Duration empty for a single time point."
        else:
            label("Onset (from start)", 1)
            self.e_on = ttk.Entry(card, textvariable=self.v_on_time, width=20)
            self.e_on.grid(row=1, column=1, sticky="w", pady=u(4))
            label("Offset (from start)", 2)
            self.e_off = ttk.Entry(card, textvariable=self.v_off_time, width=20)
            self.e_off.grid(row=2, column=1, sticky="w", pady=u(4))
            hint = "H:MM:SS.sss from the start. Leave Offset and Duration empty for a single time point."
        label("Duration (s)", 3)
        self.e_dur = ttk.Entry(card, textvariable=self.v_dur, width=14)
        self.e_dur.grid(row=3, column=1, sticky="w", pady=u(4))
        if self.doc.display_digits == 6:
            hint = hint.replace("SS.sss", "SS.ssssss")
        ttk.Label(card, text=hint, style="CardHint.TLabel", wraplength=u(380)).grid(
            row=4, column=1, columnspan=3, sticky="w", pady=(u(4), 0))
        self.l_err = ttk.Label(card, text="", style="CardError.TLabel", wraplength=u(380))
        self.l_err.grid(row=5, column=1, columnspan=3, sticky="w", pady=(u(2), 0))

        buttons = ttk.Frame(body)
        buttons.grid(row=1, column=0, sticky="e", pady=(u(12), 0))
        ttk.Button(buttons, text="Cancel", command=self.destroy).grid(row=0, column=0,
                                                                      padx=(0, u(8)))
        ttk.Button(buttons, text="OK", style="Accent.TButton", width=8,
                   command=self._ok).grid(row=0, column=1)

        # initial values
        onset = initial.onset if initial else (
            doc.record_starts[0] if doc.record_starts else Decimal(0))
        self._set_point(onset, self.v_on_day, self.v_on_time)
        if initial and initial.duration is not None:
            self._set_point(EXACT.add(onset, initial.duration), self.v_off_day, self.v_off_time)
            self.v_dur.set(fmt_duration(initial.duration).replace(" s", ""))
        elif self.clock_mode:
            self.v_off_day.set(self.v_on_day.get())
        self._initial_fields = self._fields()
        for v in (self.v_on_day, self.v_on_time, self.v_off_day, self.v_off_time, self.v_dur):
            v.trace_add("write", lambda *_, field=v: self._link(field))

        self.bind("<Escape>", lambda e: self.destroy())
        for entry in (self.e_text, self.e_on, self.e_off, self.e_dur):
            entry.bind("<Return>", lambda e: self._ok())
        self.protocol("WM_DELETE_WINDOW", self.destroy)
        self.update_idletasks()
        x = master.winfo_rootx() + (master.winfo_width() - self.winfo_reqwidth()) // 2
        y = master.winfo_rooty() + u(60)
        x = min(x, self.winfo_screenwidth() - self.winfo_reqwidth() - u(12))
        y = min(y, self.winfo_screenheight() - self.winfo_reqheight() - u(64))
        self.geometry(f"+{max(0, x)}+{max(0, y)}")
        self.e_text.focus_set()
        self.grab_set()

    # ---- conversions between the fields and seconds from start
    def _days(self) -> list[str]:
        if not self.clock_mode:
            return []
        first = self.doc.start.date()
        span = EXACT.add(start_of_day_seconds(self.doc), self.doc.length)
        scale = 10 ** self.doc.display_digits
        n = max(1, int(EXACT.multiply(span, scale).to_integral_value()) // (86400 * scale) + 1)
        if n > 3660 or n > (date.max - first).days + 1:
            return []
        return [f"Day {i + 1} · {(first + timedelta(days=i)).isoformat()}" for i in range(n)]

    def _set_point(self, sec: Decimal, v_day: tk.StringVar, v_time: tk.StringVar) -> None:
        digits = max(self.doc.display_digits, min(MAX_NUMBER_BYTES, -sec.as_tuple().exponent))
        if self.clock_mode:
            day, clock = fmt_clock(self.doc, sec, digits).split("  ")
            idx = int(day.split()[1]) - 1
            if not 0 <= idx < len(self.days):
                v_time.set("")
                return
            v_day.set(self.days[idx])
            v_time.set(clock)
        else:
            v_time.set(fmt_elapsed(sec, digits))

    def _get_point(self, v_day: tk.StringVar, v_time: tk.StringVar) -> Decimal | None:
        text = v_time.get().strip()
        if not text:
            return None
        if (self.initial and v_time is self.v_on_time
                and self._fields()[:2] == self._initial_fields[:2]):
            return self.initial.onset
        t = parse_time(text)
        if not self.clock_mode:
            return t
        if t >= 86400:
            raise AnnotationError("Use a clock time from 00:00 to 23:59:59 and select the day.")
        day = self.days.index(v_day.get())
        return EXACT.subtract(EXACT.add(day * 86400, t), start_of_day_seconds(self.doc))

    def _fields(self) -> tuple:
        return (self.v_on_day.get(), self.v_on_time.get().strip(), self.v_off_day.get(),
                self.v_off_time.get().strip(), self.v_dur.get().strip())

    def _link(self, field) -> None:
        """Synchronize fields, respecting the last explicit duration or end time."""
        if self._linking:
            return
        self._linking = True
        try:
            if field is self.v_dur:
                self._by_duration = bool(self.v_dur.get().strip())
                self._auto_day = False
                if not self._by_duration:
                    self.v_off_time.set("")
            elif field is self.v_off_time or field is self.v_off_day:
                self._by_duration = False
                if field is self.v_off_day:
                    self._auto_day = False
            on = self._get_point(self.v_on_day, self.v_on_time)
            if on is None:
                return
            if self._by_duration:
                self.v_off_time.set("")
                dur = _duration(self.v_dur.get().strip())
                if dur is not None and dur >= 0:
                    self._set_point(EXACT.add(on, dur), self.v_off_day, self.v_off_time)
                return

            if self.clock_mode and (self._auto_day or (
                    not self.v_off_time.get() and field is not self.v_off_day)):
                # Re-evaluate auto-rollover as each digit is entered. A partial
                # HH:MM must not accidentally add a day to a later HH:MM:SS.
                self.v_off_day.set(self.v_on_day.get())
                self._auto_day = False
            self.v_dur.set("")
            off = self._get_point(self.v_off_day, self.v_off_time)
            if off is None:
                return
            if self.clock_mode and off < on and self.v_off_day.get() == self.v_on_day.get():
                idx = self.days.index(self.v_on_day.get()) + 1
                if idx < len(self.days):
                    self.v_off_day.set(self.days[idx])
                    self._auto_day = True
                    off = EXACT.add(off, 86400)
            self.v_dur.set(fmt_duration(EXACT.subtract(off, on)).removesuffix(" s"))
        except (ValueError, InvalidOperation):
            pass  # Allow a partial value while typing. Validate on OK.
        finally:
            self._linking = False

    def _ok(self) -> None:
        try:
            text = self.v_text.get()
            if self.initial is None or text != self.initial.text:
                text = clean_text(text)
            on = self._get_point(self.v_on_day, self.v_on_time)
            if on is None:
                raise AnnotationError("Enter the onset time.")
            orig = (self.initial.onset, self.initial.duration) if self.initial else None
            if orig and self._fields() == self._initial_fields:
                on, dur = orig
            elif self._by_duration:
                dur = _duration(self.v_dur.get().strip())
            else:
                off = self._get_point(self.v_off_day, self.v_off_time)
                dur = None if off is None else EXACT.subtract(off, on)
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


# --- CSV export -----------------------------------------------------------------

def _csv_text(text: str) -> str:
    """Keep text as text in spreadsheet readers, including after whitespace."""
    test = text.lstrip().lstrip("\ufeff").lstrip()
    if text.startswith(("\t", "\r", "\n")) or test.startswith(tuple("=+-@＝＋－＠")):
        return "'" + text
    return text


def _export_csv(doc: AnnotationDoc, rows: tuple[Annotation, ...], dst: Path, *,
                should_stop=None) -> int:
    """Publish only a complete export. Never follow an existing destination link."""
    if (dst.suffix.lower() != ".csv" or dst.is_symlink() or ":" in dst.name
            or dst.resolve() == doc.path.resolve()):
        raise OSError("Choose a separate CSV file, away from the recording.")
    try:
        prior = dst.lstat()
    except FileNotFoundError:
        prior = None
    if prior is not None and (not stat.S_ISREG(prior.st_mode) or prior.st_nlink > 1
                              or dst.samefile(doc.path)):
        raise OSError("Choose a separate, regular CSV file.")

    with storage.temporary_sibling(dst) as (tmp, raw):
        with io.TextIOWrapper(raw, newline="", encoding="utf-8-sig") as stream:
            writer = csv.writer(stream)
            writer.writerow(["clock_time", "seconds_from_start", "duration_s", "annotation"])
            for a in sorted(rows, key=lambda item: item.onset):
                if should_stop and should_stop():
                    raise CancelledError
                writer.writerow([fmt_clock(doc, a.onset).replace("  ", " "), f"{a.onset:f}",
                                 "" if a.duration is None else f"{a.duration:f}", _csv_text(a.text)])
            stream.flush()
            storage.sync(raw)
            owner = os.fstat(raw.fileno())
        current = tmp.lstat()
        if (not os.path.samestat(owner, current) or owner.st_size != current.st_size
                or not stat.S_ISREG(current.st_mode) or current.st_nlink > 1):
            raise OSError("The temporary export changed. Retry in a private folder.")
        if should_stop and should_stop():
            raise CancelledError
        if prior is None:
            storage.publish_copy(tmp, dst)
        else:
            current = dst.lstat()
            if (not os.path.samestat(prior, current) or current.st_nlink > 1
                    or current.st_size != prior.st_size or current.st_mtime_ns != prior.st_mtime_ns
                    or current.st_ctime_ns != prior.st_ctime_ns
                    or dst.samefile(doc.path)):
                raise OSError("Export destination changed. Select another file.")
            os.replace(tmp, dst)
    return len(rows)


# --- editor window ---------------------------------------------------------------

class AnnotationEditor(tk.Toplevel):
    def __init__(self, master, theme: Theme, doc: AnnotationDoc, on_saved=None):
        super().__init__(master)
        self.theme, self.doc, self.on_saved = theme, doc, on_saved
        u = theme.u
        self.title(f"Annotations · {doc.path.name}")
        self.configure(background=PALE)
        self.work: list[Annotation] = list(doc.annotations)
        self.dirty = bool(doc.unreadable_records)   # unreadable data -> saving cleans it
        self.sort_col, self.sort_rev = "elapsed", False
        self.rows: dict[str, Annotation] = {}
        self.queue: queue.Queue = queue.Queue()
        self.saving = False
        self._filter_job = self._page_job = self._first_job = self._poll_job = None
        self._closing = False
        self._status = ""
        self._destroyed = threading.Event()
        self._stop_event = threading.Event()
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
        filename = ttk.Label(head, text=doc.path.name, style="Status.TLabel", width=1)
        filename.grid(row=0, column=1, sticky="ew", padx=u(12))
        Tooltip(filename, doc.path.name)
        self.l_info = ttk.Label(head, style="Status.TLabel")
        self.l_info.grid(row=0, column=2, sticky="e")
        self._update_info()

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
        self.e_filter.grid(row=0, column=1, sticky="ew", padx=(0, u(12)))
        Tooltip(self.e_filter, "Filter annotation text (Ctrl+F). Press Esc to clear.")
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
        scroll = ttk.Scrollbar(card, orient="horizontal", command=self.tree.xview)
        scroll.grid(row=2, column=0, sticky="ew")
        self.tree.column("text", minwidth=u(200))
        self.tree.configure(yscrollcommand=sb.set, xscrollcommand=scroll.set)
        self.tree.bind("<<TreeviewSelect>>", lambda e: self._update_state())
        self.tree.bind("<Double-1>", self._double_click)
        self.v_preview = tk.StringVar()
        self.preview = ttk.Entry(card, textvariable=self.v_preview, state="readonly", width=1)
        self.preview.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(u(6), 0))
        self.preview.grid_remove()
        Tooltip(self.preview, "Full annotation text. Select and copy any part of it.")
        self.l_note = ttk.Label(card, text="", style="CardHint.TLabel")
        self.l_note.grid(row=4, column=0, columnspan=2, sticky="w", pady=(u(8), 0))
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
        Tooltip(self.b_export, "Export shown annotations, including unsaved edits. "
                "CSV files may contain identifiers.")
        Tooltip(self.b_edit, "Edit selected annotation (Enter)")
        Tooltip(self.b_delete, "Remove selected annotations from the working list (Delete)")
        Tooltip(self.b_all, "Select all shown annotations (Ctrl+A in the table)")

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
        self.b_stop = ttk.Button(foot, text="Stop", command=self._stop)
        self.b_stop.grid(row=0, column=3)
        self.b_stop.grid_remove()
        Tooltip(self.b_revert, "Discard all unsaved changes")

        Tooltip(self.b_save, "Verify and save changes (Ctrl+S)")
        self.v_filter.trace_add("write", lambda *_: self._filter_changed())
        self.protocol("WM_DELETE_WINDOW", self._close)
        self.tree.bind("<Return>", lambda e: self._shortcut(self.b_edit))
        self.tree.bind("<Delete>", lambda e: self._shortcut(self.b_delete))
        self.tree.bind("<Control-a>", lambda e: self._shortcut(self.b_all))
        self.e_filter.bind("<Escape>", lambda e: self.v_filter.set(""))
        self.bind("<Control-f>", self._focus_filter)
        self.bind("<Control-s>", lambda e: self._shortcut(self.b_save))
        width = min(u(920), self.winfo_screenwidth() - u(16))
        height = min(u(640), self.winfo_screenheight() - u(90))
        self.minsize(min(width, u(740)), min(height, u(450)))
        self.geometry(f"{width}x{height}")
        self._update_state()
        self.l_status.configure(text="Loading the list…")
        # fill the table once the window is on screen: Tk inserts rows into a
        # visible table many times faster (20,000 rows: ~0.2 s instead of ~3 s)
        self._first_job = self.after(30, self._first_fill)

    def _update_info(self):
        doc = self.doc
        rates = doc.sample_rates

        def hz(rate):
            if rate < Decimal("0.000001"):
                return f"{rate:.3e}"
            return f"{rate:.6f}".rstrip("0").rstrip(".")

        frequency = (f"{hz(rates[0])} Hz" if len(rates) == 1 else
                     f"{hz(rates[0])}–{hz(rates[-1])} Hz")
        channels = doc.header.ns - len(doc.header.annotation_signals)
        info = [f"{channels} ch", frequency]
        if doc.start is not None:
            info.append(f"starts {doc.start:%Y-%m-%d %H:%M:%S}")
        info.append(f"{fmt_elapsed(doc.length).removesuffix('.000')} span")
        self.l_info.configure(text="  ·  ".join(info))

    def _first_fill(self) -> None:
        self._first_job = None
        self._refresh()

    def destroy(self):
        self._destroyed.set()
        self._stop_event.set()
        for job in (self._filter_job, self._page_job, self._first_job, self._poll_job):
            if job:
                self.after_cancel(job)
        self.spinner.stop()
        super().destroy()

    def _shortcut(self, button):
        if not self.saving and button.instate(["!disabled"]):
            button.invoke()
        return "break"

    def _focus_filter(self, _event):
        if not self.saving:
            self.e_filter.focus_set()
            self.e_filter.selection_range(0, "end")
        return "break"

    def _double_click(self, event):
        row = self.tree.identify_row(event.y)
        if row and self.tree.identify_region(event.x, event.y) == "cell":
            self.tree.selection_set(row)
            self._edit()
            return "break"

    def _matches(self, a):
        return self.v_filter.get().strip().casefold() in a.text.casefold()

    # ---- table
    def _key(self, a: Annotation):
        if self.sort_col == "text":
            return (a.text.casefold(), a.onset)
        if self.sort_col == "duration":
            return (Decimal(-1) if a.duration is None else a.duration, a.onset)
        return (a.onset, a.text.casefold())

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
        for job in (self._first_job, self._filter_job, self._page_job):
            if job:
                self.after_cancel(job)
        self._first_job = self._filter_job = self._page_job = None
        q = self.v_filter.get().strip().casefold()
        shown = [a for a in self.work if q in a.text.casefold()] if q else list(self.work)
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
                    self.tree.focus(iid)
                    self.tree.see(iid)
            if start + 400 < len(shown):
                self._page_job = self.after(1, page, start + 400)
            self._update_state()

        page()
        for c in COLUMNS:
            arrow = ""
            active = self.sort_col == c
            if active and (c != "clock" or self.doc.start is not None):
                arrow = "  ▼" if self.sort_rev else "  ▲"
            self.tree.heading(c, text=HEADINGS[c] + arrow)

    def _selected(self) -> list[Annotation]:
        return [self.rows[i] for i in self.tree.selection() if i in self.rows]

    def _update_state(self) -> None:
        selected = self.tree.selection() if not self._page_job else ()
        n_sel = len(selected)
        if n_sel == 1 and selected[0] in self.rows:
            value = self.rows[selected[0]].text
            if self.v_preview.get() != value:
                self.v_preview.set(value)
                self.preview.xview_moveto(0)
            self.preview.grid()
        elif self.preview.winfo_manager():
            self.preview.grid_remove()
            self.v_preview.set("")
        shown = len(self.rows)
        total = len(self.work)
        txt = f"{shown:,} of {total:,} shown" if shown != total else f"{total:,} annotations"
        if n_sel:
            txt += f" · {n_sel:,} selected"
        self.l_count.configure(text=txt)
        busy = self.saving
        self.e_filter.state(["disabled"] if busy else ["!disabled"])
        if self._filter_job or self._page_job:
            if not busy:
                self.l_status.configure(text="Updating list…")
            busy = True
        self.b_add.state(["disabled"] if busy else ["!disabled"])
        self.b_all.state(["!disabled"] if shown and not busy else ["disabled"])
        self.b_export.state(["!disabled"] if shown and not busy else ["disabled"])
        self.b_export.configure(text="Export shown…" if self.v_filter.get().strip() else "Export CSV…")
        self.b_edit.state(["!disabled"] if n_sel == 1 and not busy else ["disabled"])
        self.b_delete.state(["!disabled"] if n_sel and not busy else ["disabled"])
        self.b_save.state(["!disabled"] if self.dirty and not busy else ["disabled"])
        self.b_revert.state(["!disabled"] if self.dirty and not busy else ["disabled"])
        if not busy:
            self.l_status.configure(text=self._status or ("Unsaved changes" if self.dirty else "No changes"))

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
        self._status = ""
        self.dirty = True

    def _reveal(self, annotation):
        self._mark()
        if not self._matches(annotation):
            self.v_filter.set("")
        self._refresh(keep_selection={id(annotation)})

    def _add(self) -> None:
        if self.saving or self._filter_job or self._page_job:
            return
        dlg = AnnotationDialog(self, self.theme, self.doc, None, "Add annotation")
        self.wait_window(dlg)
        if dlg.result:
            self.work.append(dlg.result)
            self._reveal(dlg.result)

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
            # Distinguish two unsaved events with the same text and timing.
            index = next(i for i, a in enumerate(self.work) if a is old)
            self.work[index] = new
            self._reveal(new)

    def _delete(self) -> None:
        if self.saving or self._filter_job or self._page_job:
            return
        sel = self._selected()
        if not sel:
            return
        if not messagebox.askyesno(
                APP_NAME, f"Delete {len(sel):,} selected annotation{'s' if len(sel) != 1 else ''}?"
                "\nThe recording changes only when you save.", parent=self, default="no"):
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
        if self.saving:
            return
        if self.dirty and not messagebox.askyesno(
                APP_NAME, "Discard all unsaved changes?", parent=self, default="no"):
            return
        self._reload()

    def _reload(self) -> None:
        if self.saving:
            return
        path, stop = self.doc.path, self._stop_event
        self._background("Reloading…", "reload",
                         lambda: AnnotationDoc.load(path, should_stop=stop.is_set))

    def _export(self) -> None:
        if getattr(self, "saving", False):
            return
        name = filedialog.asksaveasfilename(
            parent=self, title="Export shown annotations", defaultextension=".csv",
            initialdir=str(self.doc.path.parent),
            initialfile="annotations.csv",
            filetypes=[("CSV", "*.csv")])
        if not name:
            return
        dst = Path(name)
        if dst.suffix.lower() != ".csv":
            self.l_status.configure(text="Not exported")
            messagebox.showerror(APP_NAME, "Choose a separate file with a .csv extension.", parent=self)
            return
        if self._first_job:
            self._refresh()
        if self._filter_job or self._page_job or not self.rows:
            return
        doc, rows, stop = self.doc, tuple(self.rows.values()), self._stop_event
        self._background("Exporting…", "export",
                         lambda: _export_csv(doc, rows, dst, should_stop=stop.is_set))

    def _save(self) -> None:
        if not self.dirty or self.saving:
            return
        doc, work = self.doc, tuple(self.work)
        messages, destroyed, stop = self.queue, self._destroyed, self._stop_event

        def confirm(mode):
            # Worker holds an immutable snapshot and one plan while Tk asks.
            reply = queue.Queue(maxsize=1)
            messages.put(("confirm", (mode, reply)))
            while not destroyed.is_set():
                try:
                    return reply.get(timeout=0.2)
                except queue.Empty:
                    continue
            return False

        last = -1

        def progress(done, total):
            nonlocal last
            percent = 100 * done // total if total else 0
            if percent != last:
                messages.put(("progress", percent))
                last = percent

        self._background("Checking edits…", "ok", lambda: doc.save(
            work, progress=progress, confirm=confirm, should_stop=stop.is_set))

    def _stop(self):
        if self.saving and self.b_stop.instate(["!disabled"]):
            self._stop_event.set()
            self.b_stop.state(["disabled"])
            self.l_status.configure(text="Stopping safely…")

    def _background(self, message, kind, action):
        self._stop_event.clear()
        self.saving = True
        self.b_save.grid_remove()
        self.b_stop.state(["!disabled"])
        self.b_stop.grid()
        self._status = ""
        self._update_state()
        self.spinner.grid(row=0, column=0, padx=(0, self.theme.u(10)))
        self.spinner.start()
        self.l_status.configure(text=message)
        messages = self.queue

        def run():
            try:
                messages.put((kind, action()))
            except CancelledError:
                messages.put((kind, "cancelled"))
            except Exception as e:
                messages.put(("error", (kind, str(e))))

        try:
            threading.Thread(target=run, daemon=kind == "reload").start()
        except RuntimeError as exc:
            messages.put(("error", (kind, str(exc))))
        self._poll_job = self.after(50, self._poll)

    def _confirm(self, mode):
        extra = ("\n\nUnreadable annotation data will be removed."
                 if self.doc.unreadable_records else "")
        if mode == "rewrite":
            size_mb = self.doc.header.file_size / 1e6
            prompt = (f"Replace {self.doc.path.name} with a verified rewrite?\n\n"
                      f"The recording ({size_mb:,.1f} MB) needs a new or larger annotation "
                      "channel. Make sure you have a backup and enough space for a full copy.")
            if not self.doc.header.is_edfplus:
                prompt += ("\n\nConverting to EDF+ retains existing identification details. "
                           "Run Clean separately to remove them.")
        else:
            prompt = (f"Save the edits to {self.doc.path.name}?\n\n"
                      "Only the changed annotation blocks will be written and checked.")
        return messagebox.askyesno(APP_NAME, prompt + extra, icon="warning",
                                   default="no", parent=self)

    def _poll(self) -> None:
        self._poll_job = None
        try:
            while True:
                kind, value = self.queue.get_nowait()
                if kind != "progress":
                    break
                if value < 100 and not self._stop_event.is_set():
                    stage = "Rewriting" if value < 50 else "Verifying"
                    self.l_status.configure(text=f"{stage}… {value}% overall")
        except queue.Empty:
            self._poll_job = self.after(50, self._poll)
            return
        if kind == "confirm":
            mode, reply = value
            accepted = False
            try:
                accepted = not self._stop_event.is_set() and self._confirm(mode)
                if mode != "rewrite":
                    self.b_stop.state(["disabled"])
            finally:
                reply.put(accepted)
                if not self._destroyed.is_set():
                    self._poll_job = self.after(50, self._poll)
            if accepted:
                self.l_status.configure(text="Rewriting…" if mode == "rewrite" else "Saving…")
            return
        closing, self._closing = self._closing, False
        self.saving = False
        self.b_stop.grid_remove()
        self.b_save.grid()
        self.spinner.stop()
        self.spinner.grid_remove()
        if kind == "error":
            task, error = value
            verb = {"reload": "reloaded", "export": "exported", "ok": "saved"}[task]
            self._status = f"Not {verb}" + (" · Unsaved changes" if self.dirty else "")
            self._update_state()
            messagebox.showerror(APP_NAME, f"The annotations could not be {verb}.\n\n{error}",
                                 parent=self)
            return
        if value == "cancelled":
            self._status = "Cancelled" + (" · Unsaved changes" if self.dirty else "")
            self._update_state()
            return
        if kind == "export":
            self._status = f"Exported {value:,} annotation{'s' if value != 1 else ''}"
            if self.dirty:
                self._status += " · Unsaved changes"
            self._update_state()
            return
        if kind == "reload":
            self.doc = value
            self._update_info()
            self._values.clear()
        self.work = list(self.doc.annotations)
        self.dirty = bool(self.doc.unreadable_records)
        if kind == "ok":
            self._status = "Saved" + (" (file rewritten)" if value == "rewrite" else "")
            if self.on_saved:
                self.on_saved()
            if closing and not self.dirty:
                self.destroy()
                return
        self._refresh()

    def _close(self) -> None:
        if self.saving:
            return
        active = self.grab_current()
        if isinstance(active, AnnotationDialog):
            active.lift()
            return
        if self.dirty:
            answer = messagebox.askyesnocancel(APP_NAME, "Save changes before closing?",
                                               default="cancel", parent=self)
            if answer is None:
                return
            if answer:
                self._closing = True
                self._save()
                return
        self.destroy()
