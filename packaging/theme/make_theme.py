"""Generate the theme images and command icons (BNEL Dicom Cleaner look).

Colours, radii and icon shapes follow BNEL Dicom Cleaner's Theme.java and
UiIcons.java. Images are drawn at 8x and scaled down for smooth edges, for
four display scales (100/125/150/200 %), into src/edf_deid/assets/theme/<scale>/.

    python packaging/theme/make_theme.py
"""
from __future__ import annotations

import math
from pathlib import Path

from PIL import Image, ImageDraw

OUT = Path(__file__).resolve().parents[2] / "src" / "edf_deid" / "assets" / "theme"
SCALES = {"100": 1.0, "125": 1.25, "150": 1.5, "200": 2.0}
SS = 8

INK, MUTED_ICON = "#202420", "#8A9089"
ACCENT, ACCENT_HOVER, ACCENT_PRESSED = "#5C7564", "#526A5A", "#465D4F"
SURFACE, PALE, BORDER = "#FFFFFF", "#F4F4F3", "#E3E4E1"
CONTROL_BORDER, HOVER, PRESSED = "#C8CCC7", "#F1F2F0", "#E5E7E3"
DISABLED_BG, DISABLED_BORDER = "#EFEFED", "#DADBD8"
AMBER = "#E8B54A"
CHECK_BORDER, CHECK_BORDER_HOVER = "#777777", "#555555"


def _rgba(c: str, a: int = 255):
    c = c.lstrip("#")
    return tuple(int(c[i:i + 2], 16) for i in (0, 2, 4)) + (a,)


def rounded(w, h, r, fill, border=None, bw=1.0, scale=1.0, inset_ring=None):
    """Rounded rectangle tile (w,h,r in 1x px), drawn at SS x scale then reduced."""
    W, H = round(w * scale), round(h * scale)
    k = SS
    im = Image.new("RGBA", (W * k, H * k), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    R = r * scale * k
    if border:
        d.rounded_rectangle([0, 0, W * k - 1, H * k - 1], R, fill=_rgba(border))
        b = max(1.0, bw * scale) * k
        d.rounded_rectangle([b, b, W * k - 1 - b, H * k - 1 - b], max(0, R - b),
                            fill=_rgba(fill) if fill else (0, 0, 0, 0))
        if not fill:   # keep the hole transparent
            hole = Image.new("L", im.size, 0)
            ImageDraw.Draw(hole).rounded_rectangle([b, b, W * k - 1 - b, H * k - 1 - b],
                                                   max(0, R - b), fill=255)
            im.putalpha(Image.composite(Image.new("L", im.size, 0), im.getchannel("A"), hole))
    else:
        d.rounded_rectangle([0, 0, W * k - 1, H * k - 1], R,
                            fill=_rgba(fill) if fill else (0, 0, 0, 0))
    return im.resize((W, H), Image.Resampling.LANCZOS)


def checkbox(scale, fill, border, check=None, bw=1.0, gap=8):
    """16 px box plus a transparent gap on the right (space before the label)."""
    box = _checkbox_box(scale, fill, border, check, bw)
    out = Image.new("RGBA", (box.width + round(gap * scale), box.height), (0, 0, 0, 0))
    out.paste(box, (0, 0))
    return out


def _checkbox_box(scale, fill, border, check=None, bw=1.0):
    s = 16
    im = rounded(s, s, 4, fill, border, bw, scale)
    if check:
        k = SS
        big = Image.new("RGBA", (round(s * scale) * k,) * 2, (0, 0, 0, 0))
        d = ImageDraw.Draw(big)
        u = scale * k
        pts = [(3.8 * u, 8.2 * u), (6.6 * u, 11 * u), (12.2 * u, 5.2 * u)]
        d.line(pts, fill=_rgba(check), width=round(1.8 * u), joint="curve")
        for p in (pts[0], pts[-1]):
            rr = 0.9 * u
            d.ellipse([p[0] - rr, p[1] - rr, p[0] + rr, p[1] + rr], fill=_rgba(check))
        im = Image.alpha_composite(im, big.resize(im.size, Image.Resampling.LANCZOS))
    return im


# --- icons: same 16-unit outline shapes as UiIcons.java ----------------------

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


def main() -> None:
    for name, s in SCALES.items():
        out = OUT / name
        out.mkdir(parents=True, exist_ok=True)
        imgs = {
            "button": rounded(24, 24, 6, SURFACE, CONTROL_BORDER, 1, s),
            "button-hover": rounded(24, 24, 6, HOVER, CONTROL_BORDER, 1, s),
            "button-pressed": rounded(24, 24, 6, PRESSED, CONTROL_BORDER, 1, s),
            "button-focus": rounded(24, 24, 6, SURFACE, ACCENT, 1.6, s),
            "button-disabled": rounded(24, 24, 6, DISABLED_BG, DISABLED_BORDER, 1, s),
            "accent": rounded(24, 24, 6, ACCENT, ACCENT, 1, s),
            "accent-hover": rounded(24, 24, 6, ACCENT_HOVER, ACCENT_HOVER, 1, s),
            "accent-pressed": rounded(24, 24, 6, ACCENT_PRESSED, ACCENT_PRESSED, 1, s),
            "accent-disabled": rounded(24, 24, 6, "#EDEDED", DISABLED_BORDER, 1, s),
            "tool": rounded(24, 24, 6, None, None, 1, s),
            "tool-hover": rounded(24, 24, 6, HOVER, None, 1, s),
            "tool-pressed": rounded(24, 24, 6, PRESSED, None, 1, s),
            "entry": rounded(24, 24, 6, SURFACE, CONTROL_BORDER, 1, s),
            "entry-focus": rounded(24, 24, 6, SURFACE, ACCENT, 2, s),
            "entry-invalid": rounded(24, 24, 6, SURFACE, AMBER, 2, s),
            "entry-disabled": rounded(24, 24, 6, PALE, DISABLED_BORDER, 1, s),
            "card": rounded(24, 24, 8, SURFACE, BORDER, 1, s),
            "trough": rounded(12, 5, 2.5, "#E0E0E0", None, 1, s),
            "bar": rounded(12, 5, 2.5, ACCENT, None, 1, s),
            "check": checkbox(s, SURFACE, CHECK_BORDER),
            "check-hover": checkbox(s, SURFACE, CHECK_BORDER_HOVER),
            "check-on": checkbox(s, ACCENT, ACCENT, "#FFFFFF"),
            "check-on-hover": checkbox(s, ACCENT_HOVER, ACCENT_HOVER, "#FFFFFF"),
            "check-disabled": checkbox(s, PALE, "#C2C5C0"),
            "check-on-disabled": checkbox(s, "#C8CCC7", "#C8CCC7", "#FFFFFF"),
        }
        for kind in ("folder", "add", "clean", "open", "calendar", "alert", "stop",
                     "notes", "plus", "edit", "remove", "export", "select"):
            imgs[f"icon-{kind}"] = icon(kind, INK, s)
            imgs[f"icon-{kind}-muted"] = icon(kind, MUTED_ICON, s)
        imgs["icon-clean-white"] = icon("clean", "#FFFFFF", s)
        imgs["icon-alert-amber"] = icon("alert", "#805D24", s)
        for key, im in imgs.items():
            im.save(out / f"{key}.png")
    print("theme images written to", OUT)


if __name__ == "__main__":
    main()
