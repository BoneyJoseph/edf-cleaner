"""On-screen review of source files or a completed batch. No persistent log."""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from pathlib import Path

from .theme import PALE


def size_label(count: int) -> str:
    value = float(count)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024 or unit == "TiB":
            return f"{value:,.1f} {unit}" if unit != "B" else f"{count:,} B"
        value /= 1024


def results(summary, batch=None):
    """Keep an explicit row for every file, including unattempted ones."""
    bad = dict(summary.bad)
    done = {f.source: f for f in batch.files} if batch else {}
    for path in summary.files:
        if path in bad:
            yield path, "Skipped", bad[path]
        elif batch is None:
            yield path, "Ready", size_label(summary.revisions[path].size)
        elif path not in done:
            yield path, "Not run", batch.aborted or "Stopped before completion"
        else:
            row = done[path]
            if row.error:
                yield path, "Check file" if row.changed else "Failed", row.error
            else:
                detail = "Original updated" if row.output == path else f"Copy · {row.output.name}"
                if row.annotations_removed:
                    detail += f" · {row.annotations_removed:,} events removed"
                yield path, "Review" if row.warnings else "Cleaned", " · ".join([detail, *row.warnings])


class FileReview(tk.Toplevel):
    """Populate in slices so a large batch never monopolizes the event loop."""

    def __init__(self, app, summary, batch=None):
        super().__init__(app.root)
        self.withdraw()
        self.app, self.summary = app, summary
        self.transient(app.root)
        self.title("Review files" if batch is None else "Last results")
        self.configure(background=PALE)
        u = app.theme.u
        self.geometry(f"{u(820)}x{u(460)}")
        self.minsize(u(540), u(300))
        self.columnconfigure(0, weight=1)
        self.rowconfigure(1, weight=1)
        self.paths: dict[str, Path] = {}
        self._rows = results(summary, batch)
        self._job = None
        label = ("Remove files from this selection without deleting them." if batch is None else
                 "Review output paths and warnings before sharing files.")
        ttk.Label(self, text=label).grid(row=0, column=0, sticky="w", padx=u(14), pady=u(10))
        box = ttk.Frame(self)
        box.grid(row=1, column=0, sticky="nsew", padx=u(12))
        box.columnconfigure(0, weight=1)
        box.rowconfigure(0, weight=1)
        tree = self.tree = ttk.Treeview(box, columns=("path", "status", "detail"), show="headings")
        for key, name, width in (("path", "Source file", 345), ("status", "Status", 110),
                                 ("detail", "Details", 310)):
            tree.heading(key, text=name, anchor="w")
            tree.column(key, width=u(width), anchor="w", stretch=key != "status")
        tree.grid(row=0, column=0, sticky="nsew")
        sb = ttk.Scrollbar(box, orient="vertical", command=tree.yview)
        sb.grid(row=0, column=1, sticky="ns")
        tree.configure(yscrollcommand=sb.set)
        panel = ttk.Frame(self)
        panel.grid(row=2, column=0, padx=u(14), pady=u(8), sticky="ew")
        panel.columnconfigure(0, weight=1)
        self.detail = tk.Text(panel, height=3, wrap="word", relief="flat", state="disabled",
                              background=PALE, font="BnelSmall", width=1, takefocus=False)
        self.detail.grid(row=0, column=0, sticky="ew")
        scroll = ttk.Scrollbar(panel, orient="vertical", command=self.detail.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        self.detail.configure(yscrollcommand=scroll.set)
        self.count = ttk.Label(self, style="Status.TLabel")
        self.count.grid(row=3, column=0, sticky="w", padx=u(14), pady=(0, u(12)))
        bar = ttk.Frame(self)
        bar.grid(row=3, column=0, sticky="e", padx=u(12), pady=(0, u(12)))
        self.remove = None
        if batch is None:
            self.remove = ttk.Button(bar, text="Remove selected", command=self._remove)
            self.remove.pack(side="left", padx=u(8))
            self.remove.state(["disabled"])
            tree.bind("<Delete>", self._remove)
        ttk.Button(bar, text="Close", command=self.destroy).pack(side="left")
        tree.bind("<<TreeviewSelect>>", self._selection)
        self.bind("<Escape>", lambda e: self.destroy())
        self._fill()
        self.deiconify()
        self.grab_set()
        tree.focus_set()

    def _fill(self):
        self._job = None
        for _ in range(300):
            row = next(self._rows, None)
            if row is None:
                break
            path, status, info = row
            key = self.tree.insert("", "end", values=(str(path), status, info))
            self.paths[key] = path
        else:
            self._job = self.after(5, self._fill)
        self.count.configure(text=f"{len(self.paths):,} of {len(self.summary.files):,} files")

    def _selection(self, event):
        selected = self.tree.selection()
        if self.remove is not None:
            self.remove.state(["!disabled"] if selected else ["disabled"])
        self.detail.configure(state="normal")
        self.detail.delete("1.0", "end")
        if len(selected) == 1:
            self.detail.insert("1.0", "\n".join(str(v) for v in self.tree.item(selected[0], "values")))
        elif selected:
            self.detail.insert("1.0", f"{len(selected):,} files selected")
        self.detail.configure(state="disabled")

    def _remove(self, event=None):
        excluded = {self.paths[i] for i in self.tree.selection()}
        if not excluded or self.app.worker or self.app.summary is not self.summary:
            return
        kept = [p for p in self.summary.files if p not in excluded]
        self.destroy()
        self.app._use_files(kept)

    def destroy(self):
        if self._job:
            self.after_cancel(self._job)
            self._job = None
        super().destroy()
