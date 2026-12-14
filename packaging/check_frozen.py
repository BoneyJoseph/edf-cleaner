"""Run the packaged executable on disposable data, independent of the installed package."""

import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
from hd_fixture import generate  # noqa: E402


def check(command):
    with tempfile.TemporaryDirectory() as folder:
        p = Path(folder) / "synthetic.edf"
        header, size = generate(p, 320, 4096, 10, "0.125", stride=1)
        original = p.read_bytes()
        subprocess.run([*command, folder, "--copy", "--neutral-names", "--remove-annotations",
                        "--verify-all", "--subject-id", "TEST123"], check=True, timeout=90)
        cleaned = (p.parent / "recording_000001_deid.edf").read_bytes()
        if (p.read_bytes() != original or len(cleaned) != len(original)
                or cleaned[8:88].rstrip() != b"TEST123 X X X" or b"SYNTHETIC" in cleaned
                or cleaned[256:header] != original[256:header]):
            raise RuntimeError("Packaging test failed header, copy or scrub checks")
        for r in range(10):
            start = header + r * (size + 120)
            stop = start + size
            stamp = original[stop:stop + 120].split(b"\0")[0].ljust(120, b"\0")
            if (original[start:stop] != cleaned[start:stop] or cleaned[stop:stop + 120] != stamp):
                raise RuntimeError(f"Signal or timekeeper mismatch in record {r}")
        print("Verified the packaged copy, 320 channels at 4096 Hz, all samples and timekeepers.")


if __name__ == "__main__":
    check(sys.argv[1:])
