"""Render scalable ttk control backgrounds. Toolbar glyphs are separate assets."""
from pathlib import Path
from PIL import Image, ImageDraw

OUT = Path(__file__).resolve().parents[2] / "src" / "edf_deid" / "assets" / "theme"
WHITE, ACCENT, HOVER = "#FFFFFF", "#125E82", "#0C4F71"
BORDER, FIELD, FOCUS = "#D9E2EA", "#BBCAD7", "#2475AD"
DISABLED, PRESSED, ACTIVE = "#F1F4F7", "#E0EFF8", "#F0F8FD"

# name, center, outline, radius. The corners stay fixed when ttk stretches the image.
CONTROLS = [
    ("card", WHITE, BORDER, 9),
    ("button", WHITE, FIELD, 6),
    ("button-hover", ACTIVE, "#8FAEC3", 6),
    ("button-pressed", PRESSED, FOCUS, 6),
    ("button-focus", WHITE, FOCUS, 6),
    ("button-disabled", DISABLED, BORDER, 6),
    ("accent", ACCENT, ACCENT, 6),
    ("accent-hover", HOVER, HOVER, 6),
    ("accent-pressed", "#093D5A", "#093D5A", 6),
    ("accent-disabled", "#E4EBF0", "#E4EBF0", 6),
    ("tool", WHITE, WHITE, 5),
    ("tool-hover", ACTIVE, BORDER, 5),
    ("tool-pressed", PRESSED, FIELD, 5),
    ("entry", WHITE, FIELD, 6),
    ("entry-invalid", "#FFF9F9", "#B32732", 6),
    ("entry-focus", WHITE, FOCUS, 6),
    ("entry-disabled", DISABLED, BORDER, 6),
    ("check", WHITE, "#8298AB", 4),
    ("check-hover", ACTIVE, FOCUS, 4),
    ("check-disabled", DISABLED, FIELD, 4),
    ("check-on", ACCENT, ACCENT, 4),
    ("check-on-hover", HOVER, HOVER, 4),
    ("check-on-disabled", "#A5B6C3", "#A5B6C3", 4),
    ("trough", "#E4EBF0", "#E4EBF0", 2),
    ("bar", ACCENT, ACCENT, 2),
]


SS = 8
INK, MUTED_ICON = "#202420", "#8A9089"

def _rgba(c: str, a: int = 255):
    c = c.lstrip("#")
    return tuple(int(c[i:i + 2], 16) for i in (0, 2, 4)) + (a,)


def icon(kind: str, color: str, scale: float) -> Image.Image:
    size = round(16 * scale)
    k = SS
    im = Image.new("RGBA", (size * k, size * k), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    u = size * k / 16
    w = max(1, round(1.25 * u))
    col = _rgba(color)

    def P(*pts):
        xy = [(pts[i] * u, pts[i + 1] * u) for i in range(0, len(pts), 2)]
        d.line(xy, fill=col, width=w, joint="curve")
        for x, y in (xy[0], xy[-1]):
            d.ellipse([x - w / 2, y - w / 2, x + w / 2, y + w / 2], fill=col)

    def RR(x, y, ww, hh, r):
        d.rounded_rectangle([x * u, y * u, (x + ww) * u, (y + hh) * u], r * u, outline=col, width=w)

    if kind == "folder":
        P(1.5, 4, 6, 4, 7.5, 5.5, 14.5, 5.5, 13.5, 13, 2.5, 13, 1.5, 4, 1.5, 2.5, 6, 2.5, 7.5, 4, 13, 4)
    elif kind == "add":
        RR(2, 2, 9, 12, 1); P(9, 10, 15, 10); P(12, 7, 12, 13)
    elif kind == "clean":
        P(3, 13, 11.5, 4.5, 13.5, 6.5, 5, 15, 3, 13); P(10, 1, 10, 3); P(13, 2, 14, 1)
        P(14, 4, 16, 4); P(3, 2, 3, 6); P(1, 4, 5, 4)
    elif kind == "open":       # folder with an arrow out of it
        P(1.5, 6, 1.5, 13, 13.5, 13, 13.5, 9); P(1.5, 6, 1.5, 3.5, 5.5, 3.5, 7, 5, 8, 5)
        P(9.5, 7.5, 14.5, 2.5); P(10.5, 2.5, 14.5, 2.5, 14.5, 6.5)
    elif kind == "calendar":
        RR(2, 3, 12, 11, 2); P(2, 6.5, 14, 6.5); P(5, 1.5, 5, 4); P(11, 1.5, 11, 4)
        for x in (5, 8, 11):
            for y in (9, 11.5):
                r = 0.75 * u
                d.ellipse([x * u - r, y * u - r, x * u + r, y * u + r], fill=col)
    elif kind == "alert":
        P(8, 1.5, 15, 14, 1, 14, 8, 1.5); P(8, 6, 8, 9.5)
        r = 0.85 * u
        d.ellipse([8 * u - r, 11.9 * u - r, 8 * u + r, 11.9 * u + r], fill=col)
    elif kind == "notes":       # annotations
        RR(2.5, 1.5, 11, 13, 1.5); P(5, 5, 11, 5); P(5, 8, 11, 8); P(5, 11, 9, 11)
    elif kind == "plus":
        P(8, 3, 8, 13); P(3, 8, 13, 8)
    elif kind == "edit":        # pencil
        P(2.5, 13.5, 3.2, 10.6, 10.8, 3, 13, 5.2, 5.4, 12.8, 2.5, 13.5); P(9.4, 4.4, 11.6, 6.6)
    elif kind == "remove":      # circle with a minus (as 'Remove selected' in Dicom Cleaner)
        d.ellipse([1.5 * u, 1.5 * u, 14.5 * u, 14.5 * u], outline=col, width=w); P(5, 8, 11, 8)
    elif kind == "export":      # tray with an arrow up
        P(2, 10, 2, 14, 14, 14, 14, 10); P(8, 2, 8, 10.5); P(4.8, 5.2, 8, 2, 11.2, 5.2)
    elif kind == "select":      # checked box
        RR(2, 2, 12, 12, 2); P(5, 8, 7.2, 10.2, 11, 5.8)
    elif kind == "stop":
        d.ellipse([1.5 * u, 1.5 * u, 14.5 * u, 14.5 * u], outline=col, width=w); P(5.5, 5.5, 10.5, 10.5); P(10.5, 5.5, 5.5, 10.5)
    return im.resize((size, size), Image.Resampling.LANCZOS)


def render(scale):
    def u(n):
        return round(n * scale / 100)
    dest = OUT / str(scale)
    dest.mkdir(parents=True, exist_ok=True)
    out, s, imgs = dest, scale / 100, {}
    for kind in ("folder", "add", "clean", "open", "calendar", "alert", "stop",
                 "notes", "plus", "edit", "remove", "export", "select"):
        imgs[f"icon-{kind}"] = icon(kind, INK, s)
        imgs[f"icon-{kind}-muted"] = icon(kind, MUTED_ICON, s)
    imgs["icon-clean-white"] = icon("clean", "#FFFFFF", s)
    imgs["icon-alert-amber"] = icon("alert", "#805D24", s)
    for key, im in imgs.items():
        im.save(out / f"{key}.png")
    for name, fill, border, radius in CONTROLS:
        check = name.startswith("check")
        bar = name in ("bar", "trough")
        w, h = (12, 5) if bar else (24, 16 if check else 24)
        factor = 4
        k = scale * factor / 100
        image = Image.new("RGBA", (u(w) * factor, u(h) * factor))
        draw = ImageDraw.Draw(image)
        right = image.height if check else image.width
        width = round(k * (2 if name.endswith(("focus", "invalid")) else 1))
        draw.rounded_rectangle((0, 0, right-1, image.height-1), round(radius*k),
                               fill, outline=border, width=width)
        if name.startswith("check-on"):
            draw.line([(4*k, 8*k), (7*k, 11*k), (12*k, 5*k)], WHITE, round(2*k), joint="curve")
        image.resize((u(w), u(h)), Image.Resampling.LANCZOS).save(dest / f"{name}.png")


if __name__ == "__main__":
    for scale in (100, 125, 150, 200):
        render(scale)
