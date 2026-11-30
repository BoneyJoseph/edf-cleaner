"""'bnel' ttk theme: the BNEL Dicom Cleaner look (light, sage accent).

Colours and shapes follow BNEL Dicom Cleaner's Theme.java. Rounded controls
are image elements (packaging/theme/make_theme.py renders them for 100, 125,
150 and 200 % display scaling; the closest set is used).
"""

from __future__ import annotations

import sys
import tkinter as tk
from pathlib import Path
from tkinter import font as tkfont
from tkinter import ttk

INK, MUTED = "#202420", "#596159"
ACCENT = "#5C7564"
BORDER, PALE, SURFACE = "#E3E4E1", "#F4F4F3", "#FFFFFF"
SELECTION, WARNING = "#E1E8E1", "#805D24"
DISABLED_TEXT = "#8A9089"
ERROR = "#C62828"

THEME_DIR = Path(__file__).resolve().parent / "assets" / "theme"
SCALES = {1.0: "100", 1.25: "125", 1.5: "150", 2.0: "200"}


class Theme:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.factor = max(1.0, root.winfo_fpixels("1i") / 96.0)
        nearest = min(SCALES, key=lambda s: abs(s - self.factor))
        self.dir = THEME_DIR / SCALES[nearest]
        # images live as long as the window: the theme's elements refer to them
        if not hasattr(root, "_bnel_images"):
            root._bnel_images = {}
        self._images: dict[str, tk.PhotoImage] = root._bnel_images
        self._install()

    # --- helpers ---------------------------------------------------------------
    def u(self, v: float) -> int:
        return round(v * self.factor)

    def image(self, name: str) -> tk.PhotoImage:
        if name not in self._images:
            self._images[name] = tk.PhotoImage(master=self.root, file=str(self.dir / f"{name}.png"))
        return self._images[name]

    def icon(self, kind: str, variant: str = "") -> tk.PhotoImage:
        return self.image(f"icon-{kind}" + (f"-{variant}" if variant else ""))

    # --- fonts -----------------------------------------------------------------
    def _fonts(self) -> None:
        families = set(tkfont.families(self.root))
        body = "Segoe UI" if "Segoe UI" in families else (
            "Helvetica Neue" if sys.platform == "darwin" else "DejaVu Sans")
        semi = "Segoe UI Semibold" if "Segoe UI Semibold" in families else body
        semi_weight = "normal" if semi != body else "bold"

        def mk(name, family, px, weight="normal"):
            try:
                f = tkfont.nametofont(name)
                f.configure(family=family, size=-self.u(px), weight=weight)
            except tk.TclError:
                f = tkfont.Font(root=self.root, name=name, family=family, size=-self.u(px),
                                weight=weight)
            return f

        self.f_body = mk("BnelBody", body, 13)
        self.f_small = mk("BnelSmall", body, 12)
        self.f_tiny = mk("BnelTiny", body, 11)
        self.f_heading = mk("BnelHeading", semi, 14, semi_weight)
        self.f_title = mk("BnelTitle", semi, 16, semi_weight)
        self.f_label = mk("BnelLabel", semi, 13, semi_weight)
        for n in ("TkDefaultFont", "TkTextFont", "TkMenuFont"):
            tkfont.nametofont(n).configure(family=body, size=-self.u(13))

    # --- theme ---------------------------------------------------------------------
    def _install(self) -> None:
        self._fonts()
        s = ttk.Style(self.root)
        if "bnel" in s.theme_names():     # already set up on this window
            s.theme_use("bnel")
            self.root.configure(background=PALE)
            return
        s.theme_create("bnel", parent="clam")
        s.theme_use("bnel")
        self.root.configure(background=PALE)
        img = self.image
        u = self.u

        s.configure(".", background=PALE, foreground=INK, font="BnelBody",
                    bordercolor=BORDER, troughcolor=PALE, focuscolor=ACCENT,
                    selectbackground=SELECTION, selectforeground=INK,
                    insertcolor=INK)
        s.map(".", foreground=[("disabled", DISABLED_TEXT)])

        # frames and labels: PALE window, white cards
        s.configure("TFrame", background=PALE)
        s.element_create("Bnel.Card.border", "image", img("card"), border=u(9), sticky="nsew")
        s.layout("Card.TFrame", [("Bnel.Card.border", {"sticky": "nsew"})])
        s.configure("Inner.TFrame", background=SURFACE)
        s.configure("TLabel", background=PALE, foreground=INK)
        s.configure("Title.TLabel", background=PALE, font="BnelTitle")
        s.configure("Status.TLabel", background=PALE, foreground=MUTED, font="BnelSmall")
        s.configure("Credit.TLabel", background=PALE, foreground=MUTED, font="BnelTiny")
        s.configure("Card.TLabel", background=SURFACE, foreground=INK)
        s.configure("CardHeading.TLabel", background=SURFACE, font="BnelHeading")
        s.configure("RowLabel.TLabel", background=SURFACE, font="BnelLabel")
        s.configure("CardMuted.TLabel", background=SURFACE, foreground=MUTED, font="BnelSmall")
        s.configure("CardHint.TLabel", background=SURFACE, foreground=MUTED, font="BnelTiny")
        s.configure("CardError.TLabel", background=SURFACE, foreground=ERROR, font="BnelTiny")
        s.configure("TSeparator", background=BORDER)

        # buttons
        def button(prefix, normal, hover, pressed, disabled, focus=None):
            states = [("disabled", img(disabled)), ("pressed", img(pressed)),
                      ("active", img(hover))]
            if focus:
                states.append(("focus", img(focus)))
            s.element_create(f"Bnel.{prefix}.border", "image", img(normal), *states,
                             border=u(7), sticky="nsew")

        button("Button", "button", "button-hover", "button-pressed", "button-disabled",
               "button-focus")
        button("Accent", "accent", "accent-hover", "accent-pressed", "accent-disabled")
        button("Tool", "tool", "tool-hover", "tool-pressed", "tool")
        for style, elem in (("TButton", "Button"), ("Accent.TButton", "Accent"),
                            ("Toolbutton", "Tool"), ("Day.Accent.TButton", "Accent")):
            s.layout(style, [(f"Bnel.{elem}.border", {"sticky": "nsew", "children": [
                ("Button.padding", {"sticky": "nsew", "children": [
                    ("Button.label", {"sticky": "nsew"})]})]})])
        s.configure("TButton", padding=(u(12), u(6)), anchor="center", foreground=INK,
                    background=PALE)
        s.configure("Card.TButton", background=SURFACE)
        s.configure("Accent.TButton", padding=(u(14), u(6)), anchor="center",
                    foreground="#FFFFFF", background=PALE)
        s.map("Accent.TButton", foreground=[("disabled", DISABLED_TEXT)])
        s.configure("Toolbutton", padding=(u(6), u(3)), anchor="center", background=SURFACE)
        s.configure("Day.Accent.TButton", padding=(u(6), u(3)), anchor="center",
                    foreground="#FFFFFF", background=SURFACE)   # selected calendar day
        s.configure("Icon.TButton", padding=(u(7), u(6)), background=SURFACE)
        s.configure("Footer.TButton", padding=(u(8), u(2)), background=PALE, font="BnelSmall")
        s.configure("Chip.TButton", padding=(u(8), u(4)), background=SURFACE,
                    foreground=WARNING, font="BnelSmall")

        # entry
        s.element_create("Bnel.Entry.field", "image", img("entry"),
                         ("disabled", img("entry-disabled")), ("invalid", img("entry-invalid")),
                         ("focus", img("entry-focus")), border=u(7), sticky="nsew")
        s.layout("TEntry", [("Bnel.Entry.field", {"sticky": "nsew", "children": [
            ("Entry.padding", {"sticky": "nsew", "children": [
                ("Entry.textarea", {"sticky": "nsew"})]})]})])
        s.configure("TEntry", padding=(u(8), u(5)), foreground=INK, fieldbackground=SURFACE,
                    background=SURFACE)

        # combobox (read-only dropdown), same field as the entries
        s.layout("TCombobox", [("Bnel.Entry.field", {"sticky": "nsew", "children": [
            ("Combobox.downarrow", {"side": "right", "sticky": "ns"}),
            ("Combobox.padding", {"sticky": "nsew", "children": [
                ("Combobox.textarea", {"sticky": "nsew"})]})]})])
        s.configure("TCombobox", padding=(u(8), u(5), u(4), u(5)), foreground=INK,
                    background=SURFACE, fieldbackground=SURFACE, arrowcolor=MUTED,
                    arrowsize=u(12), selectbackground=SURFACE, selectforeground=INK,
                    bordercolor=SURFACE, lightcolor=SURFACE, darkcolor=SURFACE)
        s.map("TCombobox", fieldbackground=[("readonly", SURFACE)],
              selectbackground=[("readonly", SURFACE)], selectforeground=[("readonly", INK)],
              background=[("readonly", SURFACE), ("active", "#F1F2F0")],
              bordercolor=[("readonly", SURFACE)], lightcolor=[("readonly", SURFACE)],
              darkcolor=[("readonly", SURFACE)])
        self.root.option_add("*TCombobox*Listbox.background", SURFACE)
        self.root.option_add("*TCombobox*Listbox.foreground", INK)
        self.root.option_add("*TCombobox*Listbox.selectBackground", SELECTION)
        self.root.option_add("*TCombobox*Listbox.selectForeground", INK)
        self.root.option_add("*TCombobox*Listbox.font", "BnelBody")
        self.root.option_add("*TCombobox*Listbox.borderWidth", 0)

        # checkbox
        s.element_create("Bnel.Check.indicator", "image", img("check"),
                         ("disabled selected", img("check-on-disabled")),
                         ("disabled", img("check-disabled")),
                         ("active selected", img("check-on-hover")),
                         ("selected", img("check-on")),
                         ("active", img("check-hover")), sticky="")
        s.layout("TCheckbutton", [("Checkbutton.padding", {"sticky": "nsew", "children": [
            ("Bnel.Check.indicator", {"side": "left", "sticky": ""}),
            ("Checkbutton.label", {"side": "left", "sticky": "nsew"})]})])
        s.configure("TCheckbutton", background=SURFACE, foreground=INK,
                    padding=(0, u(2), u(4), u(2)), space=u(7))
        s.map("TCheckbutton", background=[("active", SURFACE)])

        # table (Treeview) and scrollbar, as the Dicom Cleaner's metadata tables
        s.configure("Treeview", background=SURFACE, fieldbackground=SURFACE, foreground=INK,
                    rowheight=u(28), borderwidth=0, font="BnelBody")
        s.map("Treeview", background=[("selected", SELECTION)],
              foreground=[("selected", INK)])
        s.layout("Treeview", [("Treeview.treearea", {"sticky": "nsew"})])
        s.configure("Treeview.Heading", background="#F7F7F6", foreground=INK,
                    font="BnelLabel", relief="flat", borderwidth=0, padding=(u(8), u(6)))
        s.map("Treeview.Heading", background=[("active", "#F1F2F0")])
        s.configure("Vertical.TScrollbar", troughcolor=SURFACE, background="#D6D9D4",
                    bordercolor=SURFACE, lightcolor="#D6D9D4", darkcolor="#D6D9D4",
                    arrowcolor=MUTED, gripcount=0, arrowsize=u(12))
        s.map("Vertical.TScrollbar", background=[("active", "#C2C6C0")])

        # thin progress bar
        s.element_create("Bnel.Progress.trough", "image", img("trough"), border=u(2),
                         sticky="ew")
        s.element_create("Bnel.Progress.pbar", "image", img("bar"), border=u(2), sticky="nsew")
        s.layout("Horizontal.TProgressbar", [("Bnel.Progress.trough", {"sticky": "ew", "children": [
            ("Bnel.Progress.pbar", {"side": "left", "sticky": "nsew"})]})])
        s.configure("Horizontal.TProgressbar", thickness=u(5), background=PALE)
