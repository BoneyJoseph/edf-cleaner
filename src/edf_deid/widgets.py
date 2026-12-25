"""Small custom widgets: tooltip and the research-use warning banner."""

from __future__ import annotations

import tkinter as tk
from tkinter import font as tkfont

from .theme import ACCENT, BORDER, INK, PALE, SURFACE


class Tooltip:
    """Plain hover tooltip; `text` may be a string or a callable returning one."""

    def __init__(self, widget: tk.Widget, text, delay: int = 450):
        self.widget, self.text, self.delay = widget, text, delay
        self.bg, self.fg, self.bd = SURFACE, INK, BORDER
        self._job = None
        self._tip: tk.Toplevel | None = None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")
        widget.bind("<Destroy>", self._hide, add="+")
        widget.bind("<Unmap>", self._hide, add="+")

    def _schedule(self, _e=None):
        self._cancel()
        self._job = self.widget.after(self.delay, self._show)

    def _cancel(self):
        if self._job:
            self.widget.after_cancel(self._job)
            self._job = None

    def _show(self):
        self._job = None
        if self._tip is not None or not self.widget.winfo_ismapped():
            return
        text = self.text() if callable(self.text) else self.text
        if not text:
            return
        tip = self._tip = tk.Toplevel(self.widget)
        tip.withdraw()
        tip.overrideredirect(True)
        tip.attributes("-topmost", True)
        frame = tk.Frame(tip, bg=self.bd, padx=1, pady=1)
        frame.pack()
        tk.Label(frame, text=text, justify="left", bg=self.bg, fg=self.fg,
                 padx=8, pady=5, wraplength=440, font="BnelSmall").pack()
        tip.update_idletasks()
        x = self.widget.winfo_rootx()
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 6
        screen_w = self.widget.winfo_screenwidth()
        x = min(x, screen_w - tip.winfo_reqwidth() - 8)
        if y + tip.winfo_reqheight() > self.widget.winfo_screenheight() - 6:
            y = self.widget.winfo_rooty() - tip.winfo_reqheight() - 6
        tip.geometry(f"+{max(0, x)}+{max(0, y)}")
        tip.deiconify()

    def _hide(self, _e=None):
        self._cancel()
        if self._tip is not None:
            self._tip.destroy()
            self._tip = None


class ResearchBanner(tk.Canvas):
    """Permanent research-use warning (same design as BNEL Dicom Cleaner):
    amber pill, warning triangle, dark-amber lead text, red bold warning.
    Not dismissible. When space is short it drops the lead text, then shows
    the icon only; the tooltip always carries the full text."""

    LEAD = "Research use only"
    WARNING = "Not a certified de-identification tool"
    TOOLTIP = (f"{LEAD} · {WARNING}\nNot validated for HIPAA de-identification. "
               "Check the output before sharing outside your team.")

    FILL, BORDER, ICON = "#FFF9ED", "#EAD5A8", "#B7791F"
    LEAD_TEXT, SEPARATOR, WARNING_TEXT = "#5A3E0B", "#E8CC8E", "#A82E2C"

    def __init__(self, master, scale: float = 1.0, background: str = PALE):
        self.k = scale
        base = tkfont.nametofont("BnelBody").actual("family") \
            if "BnelBody" in tkfont.names() else "Segoe UI"
        px = -round(13 * scale)
        self.lead_font = tkfont.Font(family=base, size=px)
        self.warn_font = tkfont.Font(family=base, size=px, weight="bold")
        self.h = round(30 * scale)
        super().__init__(master, height=self.h, highlightthickness=0, bd=0,
                         background=background)
        self.mode = "full"
        Tooltip(self, self.TOOLTIP)
        self.bind("<Configure>", lambda e: self._draw())
        self.configure(width=self.width_for("full"))

    def u(self, v: float) -> int:
        return round(v * self.k)

    def width_for(self, mode: str) -> int:
        w = self.u(12) * 2 + self.u(16)
        if mode == "full":
            w += self.u(8) + self.lead_font.measure(self.LEAD) + self.u(8) + 1 + self.u(8) \
                + self.warn_font.measure(self.WARNING)
        elif mode == "warning":
            w += self.u(8) + self.warn_font.measure(self.WARNING)
        return w + 2

    def fit(self, available: int) -> None:
        mode = ("full" if available >= self.width_for("full") else
                "warning" if available >= self.width_for("warning") else "icon")
        if mode != self.mode or int(self.cget("width")) != self.width_for(mode):
            self.mode = mode
            self.configure(width=self.width_for(mode))
            self._draw()

    def _round_rect(self, x0, y0, x1, y1, r, **kw):
        pts = [x0 + r, y0, x1 - r, y0, x1, y0, x1, y0 + r, x1, y1 - r, x1, y1,
               x1 - r, y1, x0 + r, y1, x0, y1, x0, y1 - r, x0, y0 + r, x0, y0]
        return self.create_polygon(pts, smooth=True, **kw)

    def _draw(self) -> None:
        self.delete("all")
        w = self.width_for(self.mode) - 2
        h = self.h - 1
        self._round_rect(1, 1, w, h, self.u(8), fill=self.FILL, outline=self.BORDER)
        cy = (h + 1) / 2
        x = self.u(12)
        s, k = self.u(16), self.u(16) / 16
        y = cy - s / 2
        self.create_polygon(x + 8 * k, y + 1.6 * k, x + 15 * k, y + 14.2 * k, x + 1 * k, y + 14.2 * k,
                            outline=self.ICON, fill="", width=max(1, 1.6 * k), joinstyle="round")
        self.create_line(x + 8 * k, y + 6 * k, x + 8 * k, y + 9.6 * k, fill=self.ICON,
                         width=max(1, 1.6 * k), capstyle="round")
        d = 1.8 * k / 2
        self.create_oval(x + 8 * k - d, y + 11.6 * k - d, x + 8 * k + d, y + 11.6 * k + d,
                         fill=self.ICON, outline="")
        x += s
        if self.mode == "full":
            x += self.u(8)
            self.create_text(x, cy, text=self.LEAD, anchor="w", font=self.lead_font,
                             fill=self.LEAD_TEXT)
            x += self.lead_font.measure(self.LEAD) + self.u(8)
            self.create_line(x, cy - self.u(7), x, cy + self.u(7), fill=self.SEPARATOR)
            x += 1 + self.u(8)
        elif self.mode == "warning":
            x += self.u(8)
        if self.mode != "icon":
            self.create_text(x, cy, text=self.WARNING, anchor="w", font=self.warn_font,
                             fill=self.WARNING_TEXT)


class Spinner(tk.Canvas):
    """Small rotating ring (Windows-style busy indicator) in the accent colour."""

    def __init__(self, master, size: int = 14, color: str = ACCENT,
                 track: str = BORDER, background: str = PALE):
        super().__init__(master, width=size, height=size, highlightthickness=0, bd=0,
                         background=background)
        w = max(2, round(size / 6))
        pad = w / 2 + 1
        box = (pad, pad, size - pad, size - pad)
        self.create_oval(*box, outline=track, width=w)
        self.arc = self.create_arc(*box, start=90, extent=120, style="arc",
                                   outline=color, width=w)
        self._angle, self._job = 90, None
        self.bind("<Destroy>", lambda e: self.stop(), add="+")

    def start(self) -> None:
        if self._job is None:
            self._tick()

    def stop(self) -> None:
        if self._job is not None:
            self.after_cancel(self._job)
            self._job = None

    def _tick(self) -> None:
        self._angle = (self._angle - 24) % 360
        self.itemconfigure(self.arc, start=self._angle)
        self._job = self.after(45, self._tick)
