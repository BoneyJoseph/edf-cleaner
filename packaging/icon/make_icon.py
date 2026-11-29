"""Build the BNEL EDF Cleaner icon (same family as BNEL Dicom Cleaner).

Style: black tile, white low-poly wireframe head in profile (the same head
shape as the Dicom Cleaner icon, from head-mask.png), heavy white lettering.
The Dicom Cleaner shows an MRI brain inside the head; the EDF Cleaner shows
glowing EEG traces (sleep-type rhythms) inside a brain outline instead.

    python packaging/icon/make_icon.py

writes packaging/icon/icon-art.png (1254 px artwork) and
src/edf_deid/assets/app-icon.ico (16-256 px) + app-icon-<n>.png.
Large sizes (128, 256) show the full artwork with lettering; small sizes show
the head only, because lettering can't be read below about 100 px. Every size
gets Windows 11 style rounded corners and a thin grey rim, as in the Dicom
Cleaner's encode_icon.py. Build-machine dependencies: Pillow, numpy, scipy.
"""
from __future__ import annotations

import struct
from io import BytesIO
from pathlib import Path

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter, ImageFont
from scipy import ndimage as ndi
from scipy.spatial import Delaunay

HERE = Path(__file__).resolve().parent
ASSETS = HERE.parents[1] / "src" / "edf_deid" / "assets"
FONT_CANDIDATES = [
    "/usr/share/fonts/opentype/montserrat/Montserrat-ExtraBold.otf",
    str(HERE / "Montserrat-ExtraBold.otf"),
]
SIZE = 1254
SS = 2                                   # supersampling for smooth lines
LINES = [("BNEL", 746), ("EDF", 894), ("CLEANER", 1044)]   # same layout as Dicom
CAP_HEIGHT, TEXT_CX = 123, 637
SIZES = (16, 24, 32, 48, 64, 128, 256)
HEAD_BOX = (170, 25, 1125, 735)
RIM = (122, 127, 124)
rng = np.random.default_rng(7)           # fixed seed: the art is reproducible


def load_mask(name: str) -> np.ndarray:
    m = Image.open(HERE / name).convert("L").resize((SIZE * SS,) * 2, Image.Resampling.BILINEAR)
    return np.asarray(m) > 127


def glow(layer: Image.Image, radius: float, strength: float) -> Image.Image:
    blur = layer.filter(ImageFilter.GaussianBlur(radius))
    return ImageChops.add(layer, ImageEnhance.Brightness(blur).enhance(strength))


# --- pieces of the artwork -------------------------------------------------

def mesh_layer(head: np.ndarray, small: bool = False) -> Image.Image:
    n = SIZE * SS
    edge = head ^ ndi.binary_erosion(head, iterations=2)
    ey, ex = np.nonzero(edge)
    pick = rng.choice(len(ex), 120 if small else 340, replace=False)
    pts = [(ex[i], ey[i]) for i in pick]
    # interior points, roughly evenly spaced (rejection sampling)
    min_d = (80 if small else 36) * SS
    tries = 0
    while tries < 40000:
        tries += 1
        x, y = rng.uniform(0, n), rng.uniform(0, n)
        if not head[int(y), int(x)]:
            continue
        if pts and np.min(np.hypot(*(np.array(pts) - (x, y)).T)) < min_d:
            continue
        pts.append((x, y))
    pts = np.array(pts)
    tri = Delaunay(pts)
    near = ndi.binary_dilation(head, iterations=4 * SS)
    img = Image.new("L", (n, n), 0)
    d = ImageDraw.Draw(img)
    edges = set()
    for s in tri.simplices:
        for a, b in ((s[0], s[1]), (s[1], s[2]), (s[2], s[0])):
            edges.add((min(a, b), max(a, b)))
    for a, b in edges:
        p, q = pts[a], pts[b]
        mid = (p + q) / 2
        if np.hypot(*(p - q)) > 170 * SS or not near[int(mid[1]), int(mid[0])]:
            continue
        d.line([tuple(p), tuple(q)], fill=int(rng.uniform(55, 170)),
               width=int((4 if small else 1.2) * SS))
    for x, y in pts:
        if not small and rng.random() < 0.45:   # only some vertices get a node dot
            r = rng.uniform(1.0, 2.2) * SS
            d.ellipse([x - r, y - r, x + r, y + r], fill=int(rng.uniform(150, 235)))
    # bright outer shell
    shell = ndi.binary_dilation(head, iterations=(12 if small else 2) * SS) ^ head
    img = ImageChops.lighter(img, Image.fromarray((shell * 235).astype(np.uint8)))
    return glow(img, 3 * SS, 0.9)


def eeg_signal(kind: str, t: np.ndarray) -> np.ndarray:
    noise = np.convolve(rng.normal(0, 1, t.size), np.ones(9) / 9, "same")
    if kind == "alpha":
        return 0.55 * np.sin(2 * np.pi * 10 * t) * (0.6 + 0.4 * np.sin(2 * np.pi * 0.7 * t)) + 0.25 * noise
    if kind == "spindle":
        env = np.exp(-((t - 0.55) / 0.12) ** 2)
        return 0.25 * noise + env * 0.95 * np.sin(2 * np.pi * 13 * t)
    if kind == "kcomplex":
        k = -1.5 * np.exp(-((t - 0.4) / 0.035) ** 2) + 1.0 * np.exp(-((t - 0.5) / 0.06) ** 2)
        return k + 0.25 * noise + 0.2 * np.sin(2 * np.pi * 7 * t)
    if kind == "delta":
        return 0.9 * np.sin(2 * np.pi * 1.6 * t + 0.6) + 0.3 * np.sin(2 * np.pi * 3.1 * t) + 0.2 * noise
    if kind == "beta":
        return 0.3 * np.sin(2 * np.pi * 22 * t) + 0.25 * np.sin(2 * np.pi * 31 * t + 1) + 0.25 * noise
    if kind == "theta":
        return 0.6 * np.sin(2 * np.pi * 6 * t) + 0.35 * noise
    return 0.5 * noise


def eeg_layer(brain: np.ndarray, small: bool = False) -> Image.Image:
    n = SIZE * SS
    ys, xs = np.nonzero(brain)
    top, bottom = ys.min(), ys.max()
    kinds = (["alpha", "kcomplex", "delta"] if small else
             ["beta", "alpha", "spindle", "kcomplex", "theta", "delta", "alpha", "spindle"])
    rows = np.linspace(top + 0.09 * (bottom - top), bottom - 0.08 * (bottom - top), len(kinds))
    img = Image.new("L", (n, n), 0)
    d = ImageDraw.Draw(img)
    # faint 'EEG paper' time grid
    for x in range(xs.min(), xs.max(), 62 * SS if not small else 10 ** 9):
        d.line([(x, top), (x, bottom)], fill=34, width=SS)
    amp = (48 if small else 21) * SS
    for kind, y0 in zip(kinds, rows):
        t = np.linspace(0, 1, 900)
        x = xs.min() + t * (xs.max() - xs.min())
        sig = eeg_signal(kind, t)
        if small:   # smooth away fine wiggles that turn to mush at 16-48 px
            sig = np.convolve(sig, np.ones(25) / 25, "same")
            sig[:12], sig[-12:] = sig[12], sig[-13]
        y = y0 + amp * sig
        d.line(list(zip(x, y)), fill=255, width=int((16 if small else 3.2) * SS), joint="curve")
    feather = Image.fromarray((ndi.gaussian_filter(brain.astype(float), 14 * SS) * 255).clip(0, 255).astype(np.uint8))
    img = ImageChops.multiply(img, feather)
    traces = glow(img, 5 * SS, 1.1)
    # dim brain body (brighter in the middle) + thin rim, so the shape reads as a brain
    cy, cx = ys.mean(), xs.mean()
    yy, xx = np.mgrid[0:n, 0:n]
    radial = np.clip(1 - np.hypot((xx - cx) / (np.ptp(xs) * 0.6), (yy - cy) / (np.ptp(ys) * 0.6)), 0, 1)
    body = ndi.gaussian_filter(brain.astype(float), 18 * SS) * (10 + 34 * radial)
    rim_w = (10 if small else 3) * SS
    rim = ndi.gaussian_filter((brain ^ ndi.binary_erosion(brain, iterations=rim_w)).astype(float), SS) * (150 if small else 190)
    base = Image.fromarray(np.clip(np.maximum(body, rim), 0, 255).astype(np.uint8))
    return ImageChops.lighter(glow(base, 4 * SS, 0.6), traces)


def text_layer() -> tuple[Image.Image, Image.Image]:
    n = SIZE * SS
    font_path = next(p for p in FONT_CANDIDATES if Path(p).exists())
    size = 100
    while True:     # pick the font size whose cap height matches the Dicom icon
        f = ImageFont.truetype(font_path, size * SS)
        b = f.getbbox("H")
        if b[3] - b[1] >= CAP_HEIGHT * SS:
            break
        size += 1
    txt = Image.new("L", (n, n), 0)
    d = ImageDraw.Draw(txt)
    for word, top in LINES:
        bx = f.getbbox(word)
        x = TEXT_CX * SS - (bx[2] - bx[0]) / 2 - bx[0]
        d.text((x, top * SS - bx[1]), word, font=f, fill=255)
    shadow = txt.filter(ImageFilter.MaxFilter(9)).filter(ImageFilter.GaussianBlur(9 * SS))
    return txt, shadow


def render_art(small: bool = False) -> Image.Image:
    n = SIZE * SS
    head = load_mask("head-mask.png")
    brain = load_mask("brain-mask.png")
    mesh = mesh_layer(head, small)
    yy = np.linspace(0, 1, n)[:, None] * np.ones((1, n))
    fade = np.clip((1.0 - yy) / 0.22, 0.25, 1.0)              # mesh fades toward the bottom
    mesh = Image.fromarray((np.asarray(mesh) * fade).astype(np.uint8))
    eeg = eeg_layer(brain, small)
    over_brain = ndi.gaussian_filter(brain.astype(float), 8 * SS)
    mesh_dim = Image.fromarray((np.asarray(mesh) * (1 - 0.6 * over_brain)).astype(np.uint8))
    art = ImageChops.lighter(eeg, mesh_dim)
    if not small:
        txt, shadow = text_layer()
        art = ImageChops.subtract(art, shadow)
        art = ImageChops.lighter(art, txt)
    return art.resize((SIZE, SIZE), Image.Resampling.LANCZOS).convert("RGB")


# --- icon sizes and ICO (same method as the Dicom Cleaner) -------------------

def head_only(art: Image.Image) -> Image.Image:
    head = art.crop(HEAD_BOX)
    w, h = head.size
    side = w + 40
    square = Image.new("RGB", (side, side), (0, 0, 0))
    fade = Image.linear_gradient("L").resize((w, h)).point(
        lambda v: 255 if v < 200 else int(255 * (255 - v) / 55))
    square.paste(head, (20, (side - h) // 2 + 30), fade)
    return square


def finish(image: Image.Image, size: int) -> Image.Image:
    big = size * 4
    radius = round(big * (0.18 if size <= 32 else 0.16))
    rim = max(4, round(big * 0.014))
    tile = image.resize((big, big), Image.Resampling.LANCZOS).convert("RGBA")
    mask = Image.new("L", (big, big), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, big - 1, big - 1], radius, fill=255)
    ImageDraw.Draw(tile).rounded_rectangle(
        [rim // 2, rim // 2, big - 1 - rim // 2, big - 1 - rim // 2],
        radius - rim // 2, outline=RIM + (255,), width=rim)
    tile.putalpha(mask)
    return tile.resize((size, size), Image.Resampling.LANCZOS)


def render_sizes(art: Image.Image, small_art: Image.Image) -> dict[int, Image.Image]:
    small = head_only(small_art)
    images = {}
    for size in SIZES:
        if size >= 128:
            src = art.resize((size, size), Image.Resampling.LANCZOS)
        else:
            src = small.resize((size, size), Image.Resampling.LANCZOS)
            src = ImageEnhance.Contrast(src).enhance(1.15 if size >= 48 else 1.35)
            if size <= 32:
                src = src.filter(ImageFilter.UnsharpMask(1, 90, 2))
        images[size] = finish(src, size)
    return images


def encode_ico(images: dict[int, Image.Image], dest: Path) -> None:
    """Explorer-compatible ICO: 32-bit DIBs for small sizes, PNG for 256."""
    entries, payloads = [], []
    offset = 6 + 16 * len(SIZES)
    for size in SIZES:
        image = images[size]
        if size == 256:
            buf = BytesIO()
            image.save(buf, format="PNG")
            data = buf.getvalue()
        else:
            bottom_up = image.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
            xor = bottom_up.tobytes("raw", "BGRA")
            stride = ((size + 31) // 32) * 4
            mask = bytearray(stride * size)
            alpha = bottom_up.getchannel("A").load()
            for y in range(size):
                for x in range(size):
                    if alpha[x, y] == 0:
                        mask[y * stride + x // 8] |= 0x80 >> (x % 8)
            data = struct.pack("<IiiHHIIiiII", 40, size, size * 2, 1, 32, 0,
                               len(xor) + len(mask), 0, 0, 0, 0) + xor + bytes(mask)
        entries.append(struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32,
                                   len(data), offset))
        payloads.append(data)
        offset += len(data)
    dest.write_bytes(struct.pack("<HHH", 0, 1, len(SIZES)) + b"".join(entries) + b"".join(payloads))
    with Image.open(dest) as check:   # an independent decoder must read every size back
        assert check.ico.sizes() == {(n, n) for n in SIZES}
        for size in SIZES:
            assert check.ico.getimage((size, size)).convert("RGBA").tobytes() == images[size].tobytes()


def main() -> None:
    art = render_art()
    art.save(HERE / "icon-art.png")
    images = render_sizes(art, render_art(small=True))
    ASSETS.mkdir(parents=True, exist_ok=True)
    encode_ico(images, ASSETS / "app-icon.ico")
    for size, im in images.items():
        im.save(ASSETS / (f"app-icon-{size}.png" if size != 256 else "app-icon.png"))
    print("wrote", HERE / "icon-art.png", "and", ASSETS)


if __name__ == "__main__":
    main()
