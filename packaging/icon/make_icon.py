"""Pack the pearl EDF CLEANER artwork into multi-resolution Windows and Tk icons.

Run with python packaging/icon/make_icon.py. Uses the checked-in square master.
"""
from __future__ import annotations

import struct
from io import BytesIO
from pathlib import Path

from PIL import Image

HERE = Path(__file__).resolve().parent
ASSETS = HERE.parents[1] / "src" / "edf_deid" / "assets"
SIZES = (16, 20, 24, 32, 40, 48, 64, 96, 128, 256)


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
    with Image.open(HERE / "icon-art.png") as source:
        if source.width != source.height or source.width < 256:
            raise ValueError("Need square artwork at least 256 pixels wide")
        art = source.convert("RGBA")
    images = {n: art.resize((n, n), Image.Resampling.LANCZOS) for n in SIZES}
    ASSETS.mkdir(parents=True, exist_ok=True)
    encode_ico(images, ASSETS / "app-icon.ico")
    for n, im in images.items():
        if n in (16, 24, 32, 48, 64, 128, 256):
            im.save(ASSETS / (f"app-icon-{n}.png" if n != 256 else "app-icon.png"))


if __name__ == "__main__":
    main()
