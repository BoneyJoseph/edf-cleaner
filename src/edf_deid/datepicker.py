"""Compact date field with a calendar popup (pure ttk, matches the theme)."""

from __future__ import annotations

import calendar
import tkinter as tk
from datetime import date, timedelta
from tkinter import ttk
from typing import Callable

WEEKDAYS = ("Mo", "Tu", "We", "Th", "Fr", "Sa", "Su")


class DatePicker(ttk.Frame):
    """Entry showing YYYY-MM-DD plus a button that opens a month calendar.

    The entry can also be typed into. `get()` returns a date or raises
    ValueError; `on_change` is called whenever the value changes."""

    def __init__(self, master, value: date, min_year: int, max_year: int,
                 on_change: Callable[[], None] | None = None,
                 icon: tk.PhotoImage | None = None):
        super().__init__(master, style="Inner.TFrame")
        self.min_year, self.max_year = min_year, max_year
        self.on_change = on_change
        self.var = tk.StringVar(value=value.isoformat())
        self.entry = ttk.Entry(self, textvariable=self.var, width=12)
        self.entry.grid(row=0, column=0)
        if icon is not None:   # compact square button with a calendar glyph
            self.button = ttk.Button(self, image=icon, command=self.open, style="Icon.TButton")
        else:
            self.button = ttk.Button(self, text="Calendar ▾", command=self.open)
        self.button.grid(row=0, column=1, padx=(6, 0), sticky="ns")
        self.var.trace_add("write", lambda *_: self.on_change and self.on_change())
        self.entry.bind("<Alt-Down>", self._open_key)
        self.button.bind("<Return>", self._open_key)
        self.popup: tk.Toplevel | None = None

    # --- value -------------------------------------------------------------

    def get(self) -> date:
        text = self.var.get().strip()
        try:
            d = date.fromisoformat(text)
            if d.isoformat() != text:  # reject week dates and YYYYMMDD on Python >=3.11
                raise ValueError
        except ValueError:
            raise ValueError("Enter the date as YYYY-MM-DD, e.g. 2000-01-01") from None
        if not self.min_year <= d.year <= self.max_year:
            raise ValueError(f"EDF dates must be between {self.min_year} and "
                             f"{self.max_year}")
        return d

    def set(self, d: date) -> None:
        self.var.set(d.isoformat())

    def state(self, spec=None):
        if spec is not None:
            self.entry.state(spec)
            self.button.state(spec)
            if self.popup is not None and self.entry.instate(["disabled"]):
                self.close()
        return self.entry.state()

    # --- popup ---------------------------------------------------------------

    def _open_key(self, _event):
        self.open()
        return "break"

    def open(self) -> None:
        if self.entry.instate(["disabled"]):
            return
        if self.popup is not None:
            self.close()
            return
        try:
            self.selected = self.get()
        except ValueError:
            self.selected = date(max(self.min_year, min(2000, self.max_year)), 1, 1)
        self.shown = (self.selected.year, self.selected.month)

        top = self.popup = tk.Toplevel(self)
        top.withdraw()
        top.overrideredirect(True)
        top.transient(self.winfo_toplevel())
        outer = ttk.Frame(top, style="Card.TFrame", padding=8)
        outer.pack(fill="both", expand=True)

        head = ttk.Frame(outer, style="Inner.TFrame")
        head.grid(row=0, column=0, sticky="ew", pady=(0, 6))
        head.columnconfigure(2, weight=1)
        self.arrows = {}
        for i, (txt, step) in enumerate((("«", -12), ("‹", -1), ("›", 1), ("»", 12))):
            arrow = ttk.Button(head, text=txt, width=2, style="Toolbutton",
                               command=lambda s=step: self._move(s))
            arrow.grid(row=0, column=i if i < 2 else i + 1)
            self.arrows[step] = arrow
        self.title = ttk.Label(head, anchor="center", style="CardHeading.TLabel")
        self.title.grid(row=0, column=2, sticky="ew", padx=6)

        self.grid_frame = ttk.Frame(outer, style="Inner.TFrame")
        self.grid_frame.grid(row=1, column=0)
        for c, wd in enumerate(WEEKDAYS):
            ttk.Label(self.grid_frame, text=wd, anchor="center", width=4,
                      style="CardMuted.TLabel").grid(row=0, column=c, pady=(0, 2))
        self.cells: list[ttk.Button] = []
        for r in range(6):
            for c in range(7):
                b = ttk.Button(self.grid_frame, width=3, style="Toolbutton",
                               command=lambda i=7*r+c: self._pick(self.dates[i]))
                b.grid(row=r + 1, column=c, padx=1, pady=1)
                self.cells.append(b)
        # fix the cell size so empty cells can be hidden without the grid jumping
        top.update_idletasks()
        cw, ch = self.cells[0].winfo_reqwidth(), self.cells[0].winfo_reqheight()
        for c in range(7):
            self.grid_frame.columnconfigure(c, minsize=cw + 2)
        for r in range(1, 7):
            self.grid_frame.rowconfigure(r, minsize=ch + 2)
        self._render()

        top.update_idletasks()
        w, hgt = top.winfo_reqwidth(), top.winfo_reqheight()
        sw, sh = top.winfo_screenwidth(), top.winfo_screenheight()
        x = self.entry.winfo_rootx()
        y = self.entry.winfo_rooty() + self.entry.winfo_height() + 4
        if y + hgt > sh - 8:              # no room below: open above the field
            y = self.entry.winfo_rooty() - hgt - 4
        x = max(8, min(x, sw - w - 8))
        y = max(8, min(y, sh - hgt - 8))
        top.geometry(f"+{x}+{y}")
        top.deiconify()
        top.lift()
        top.bind("<Escape>", lambda e: self.close())
        for key, delta in (("Left", -1), ("Right", 1), ("Up", -7), ("Down", 7)):
            top.bind(f"<{key}>", lambda e, days=delta: self._step(days))
        top.bind("<Prior>", lambda e: self._move(-1))
        top.bind("<Next>", lambda e: self._move(1))
        for widget in (top, *self.arrows.values(), *self.cells):
            widget.bind("<Return>", self._accept)
        top.bind("<ButtonPress-1>", self._maybe_close, add="+")
        top.update_idletasks()
        top.grab_set()
        top.focus_set()

    def _maybe_close(self, event) -> None:
        top = self.popup
        if top is None:
            return
        x, y = event.x_root, event.y_root
        inside = (top.winfo_rootx() <= x < top.winfo_rootx() + top.winfo_width()
                  and top.winfo_rooty() <= y < top.winfo_rooty() + top.winfo_height())
        if not inside:
            self.close()

    def close(self) -> None:
        if self.popup is not None:
            top, self.popup = self.popup, None
            top.grab_release()
            top.destroy()
            if self.entry.instate(["!disabled"]):
                self.entry.focus_set()

    def _step(self, days: int) -> str:
        try:
            candidate = self.selected + timedelta(days=days)
        except OverflowError:
            return "break"
        if self.min_year <= candidate.year <= self.max_year:
            self.selected = candidate
            self.shown = (candidate.year, candidate.month)
            self._render()
            self.popup.focus_set()
        return "break"

    def _accept(self, event) -> str:
        if isinstance(event.widget, ttk.Button):
            event.widget.invoke()
        else:
            self._pick(self.selected)
        return "break"

    def _move(self, months: int) -> None:
        y, m = self.shown
        idx = y * 12 + (m - 1) + months
        y, m = divmod(idx, 12)
        if self.min_year <= y <= self.max_year:
            self.shown = (y, m + 1)
            self.selected = date(y, m + 1, min(self.selected.day, calendar.monthrange(y, m + 1)[1]))
            self._render()
            self.popup.focus_set()

    def _render(self) -> None:
        y, m = self.shown
        self.title.configure(text=f"{calendar.month_name[m]} {y}")
        for step, button in self.arrows.items():
            year = (y * 12 + m - 1 + step) // 12
            button.state(["!disabled"] if self.min_year <= year <= self.max_year else ["disabled"])
        weeks = calendar.Calendar(firstweekday=0).monthdayscalendar(y, m)
        weeks += [[0] * 7] * (6 - len(weeks))
        self.dates = [date(y, m, day) if day else None for week in weeks for day in week]
        for i, d in enumerate(self.dates):
            b = self.cells[i]
            if d is None:
                b.grid_remove()
                continue
            b.grid()
            sel = d == self.selected
            b.configure(text=str(d.day), style="Day.Accent.TButton" if sel else "Toolbutton")

    def _pick(self, d: date) -> None:
        self.set(d)
        self.close()
