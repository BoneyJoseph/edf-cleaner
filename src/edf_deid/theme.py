"""Pearl white ttk controls with high-contrast ink and blue selection states."""

from __future__ import annotations

import sys
import tkinter as tk
from pathlib import Path
from tkinter import font as tkfont
from tkinter import ttk

INK, MUTED = "#192737", "#526679"
ACCENT = "#125E82"
BORDER, PALE, SURFACE = "#D9E2EA", "#F6F8FB", "#FFFFFF"
SELECTION, WARNING = "#D8ECFB", "#865015"
DISABLED_TEXT = "#728292"
ERROR = "#B32732"

THEME_DIR = Path(__file__).resolve().parent / "assets" / "theme"
SCALES = {1.0: "100", 1.25: "125", 1.5: "150", 2.0: "200"}


class Theme:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.factor = max(1.0, min(root.winfo_fpixels("1i") / 96.0,
                                   root.winfo_screenwidth() / 900,
                                   root.winfo_screenheight() / 710))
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
                f = tkfont.nametofont(name, root=self.root)
                f.configure(family=family, size=-self.u(px), weight=weight)
            except tk.TclError:
                f = tkfont.Font(root=self.root, name=name, family=family, size=-self.u(px),
                                weight=weight)
            return f

        self.f_body = mk("BnelBody", body, 14)
        self.f_small = mk("BnelSmall", body, 12)
        self.f_tiny = mk("BnelTiny", body, 12)
        self.f_heading = mk("BnelHeading", semi, 15, semi_weight)
        self.f_title = mk("BnelTitle", semi, 19, semi_weight)
        self.f_label = mk("BnelLabel", semi, 13, semi_weight)
        for n in ("TkDefaultFont", "TkTextFont", "TkMenuFont"):
            tkfont.nametofont(n, root=self.root).configure(family=body, size=-self.u(14))

    # --- theme ---------------------------------------------------------------------
    def _install(self) -> None:
        self._fonts()
        s = ttk.Style(self.root)
        if "bnel" in s.theme_names():     # already set up on this window
            s.theme_use("bnel")
            self.root.configure(background=PALE)
            return
        self._entry_menu()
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
        s.configure("Warning.TLabel", background=SURFACE, foreground=WARNING, font="BnelLabel")
        s.configure("Summary.TLabel", background=SURFACE, foreground=ACCENT, font="BnelLabel")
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
        button("Accent", "accent", "accent-hover", "accent-pressed", "accent-disabled", "accent-pressed")
        button("Tool", "tool", "tool-hover", "tool-pressed", "tool", "button-focus")
        for style, elem in (("TButton", "Button"), ("Accent.TButton", "Accent"),
                            ("Toolbutton", "Tool"), ("Day.Accent.TButton", "Accent")):
            s.layout(style, [(f"Bnel.{elem}.border", {"sticky": "nsew", "children": [
                ("Button.padding", {"sticky": "nsew", "children": [
                    ("Button.label", {"sticky": "nsew"})]})]})])
        s.configure("TButton", padding=(u(10), u(7)), anchor="center", foreground=INK,
                    background=PALE)
        s.configure("Card.TButton", background=SURFACE)
        s.configure("Accent.TButton", padding=(u(16), u(7)), anchor="center", font="BnelLabel",
                    foreground="#FFFFFF", background=PALE)
        s.map("Accent.TButton", foreground=[("disabled", DISABLED_TEXT)])
        s.configure("Toolbutton", padding=(u(6), u(3)), anchor="center", background=SURFACE)
        s.configure("Day.Accent.TButton", padding=(u(6), u(3)), anchor="center",
                    foreground="#FFFFFF", background=SURFACE)   # selected calendar day
        s.configure("Icon.TButton", padding=(u(7), u(6)), background=SURFACE)
        s.configure("Footer.TButton", padding=(u(8), u(2)), background=PALE, font="BnelSmall")
        s.configure("Small.TButton", padding=(u(9), u(4)), background=SURFACE,
                    foreground=ACCENT, font="BnelSmall")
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
              background=[("readonly", SURFACE), ("active", "#EAF4FC")],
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
        s.map("TCheckbutton", background=[("focus", SELECTION), ("active", "#F0F8FD")],
              foreground=[("disabled", DISABLED_TEXT), ("focus", ACCENT)])

        # table (Treeview) and scrollbar
        s.configure("Treeview", background=SURFACE, fieldbackground=SURFACE, foreground=INK,
                    rowheight=u(28), borderwidth=0, font="BnelBody")
        s.map("Treeview", background=[("selected", SELECTION)],
              foreground=[("selected", INK)])
        s.layout("Treeview", [("Treeview.treearea", {"sticky": "nsew"})])
        s.configure("Treeview.Heading", background="#F5F8FB", foreground=INK,
                    font="BnelLabel", relief="flat", borderwidth=0, padding=(u(8), u(6)))
        s.map("Treeview.Heading", background=[("active", "#EAF4FC")])
        s.configure("Vertical.TScrollbar", troughcolor=SURFACE, background="#D3DFE8",
                    bordercolor=SURFACE, lightcolor="#D3DFE8", darkcolor="#D3DFE8",
                    arrowcolor=MUTED, gripcount=0, arrowsize=u(12))
        s.map("Vertical.TScrollbar", background=[("active", "#9FAFBC")])

        # thin progress bar
        s.element_create("Bnel.Progress.trough", "image", img("trough"), border=u(2),
                         sticky="ew")
        s.element_create("Bnel.Progress.pbar", "image", img("bar"), border=u(2), sticky="nsew")
        s.layout("Horizontal.TProgressbar", [("Bnel.Progress.trough", {"sticky": "ew", "children": [
            ("Bnel.Progress.pbar", {"side": "left", "sticky": "nsew"})]})])
        s.configure("Horizontal.TProgressbar", thickness=u(5), background=PALE)

    def _entry_menu(self):
        """Give text fields a consistent edit menu, including in modal dialogs."""
        def popup(event):
            entry = event.widget
            if entry.instate(["disabled"]):
                return "break"
            entry.focus_set()
            editable = entry.instate(["!readonly"])
            selected = entry.selection_present()
            menu = tk.Menu(entry, tearoff=False)
            for text, action, allow in (
                ("Cut", "Cut", selected and editable),
                ("Copy", "Copy", selected),
                ("Paste", "Paste", editable),
                ("Select all", "SelectAll", True),
            ):
                menu.add_command(label=text, state="normal" if allow else "disabled",
                                 command=lambda a=action: entry.event_generate(f"<<{a}>>"))
            if event.keysym == "F10":
                x, y = entry.winfo_rootx(), entry.winfo_rooty() + entry.winfo_height()
            else:
                x, y = event.x_root, event.y_root
            try:
                menu.tk_popup(x, y)
            finally:
                # Tk on X11 returns before a command fires.
                if sys.platform == "win32":
                    menu.destroy()
                else:
                    menu.bind("<Unmap>", lambda e: menu.after_idle(menu.destroy))
            return "break"

        for event in ("<Button-2>" if sys.platform == "darwin" else "<Button-3>",
                      "<Shift-F10>"):
            self.root.bind_class("TEntry", event, popup)
