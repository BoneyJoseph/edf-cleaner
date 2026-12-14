"""Run a synthetic high-density profile in a private temporary directory."""

import argparse
import json
import os
import platform
import shutil
import statistics
import sys
import tempfile
import time
from decimal import Decimal
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(BASE / "src"), str(BASE / "tests")]
from hd_fixture import generate  # noqa: E402

from edf_deid import __version__, core  # noqa: E402
from edf_deid.annotations import Annotation, AnnotationDoc  # noqa: E402

# channels, rate, records, duration (seconds)
PROFILES = {
    "short": (32, 4000, 1000, "0.02"),
    "wide": (320, 4096, 640, "1"),
    "dense": (384, 4096, 8192, "0.015625"),
    "large": (384, 4096, 1536, "1"),
    "fast": (512, 8192, 48, "1"),
    "day": (16, 256, 86400, "1"),
    "sparse-day": (384, 4096, 86400, "1"),
}


def run(profile, repeats=1):
    channels, rate, records, duration = PROFILES[profile]
    sparse = profile == "sparse-day"
    if sparse and not sys.platform.startswith("linux"):
        raise ValueError("The sparse offset test requires a sparse-capable Linux test volume.")
    results = {}
    meta = dict(version=__version__, platform=platform.system(), profile=profile, channels=channels,
                Hz=rate, records=records, seconds_per_record=duration, sparse=sparse)

    def measure(name, action):
        start = time.perf_counter()
        result = action()
        results.setdefault(name, []).append(round(1000 * (time.perf_counter() - start), 3))
        return result

    def batch(**options):
        r = core.run_batch(root, core.Options(**options), files=[p])
        if r.failed or r.aborted or len(r.ok) != 1:
            raise RuntimeError(r)
        return r.ok[0]

    with tempfile.TemporaryDirectory(prefix="edf-benchmark-") as folder:
        root = Path(folder)
        p = root / "input.edf"
        required = 2.2 * records * (channels * rate * float(duration) * 2 + 512)
        if sparse:
            required = records * 16384
            with p.open("wb") as f:
                f.seek(1024 * 1024)
                f.write(b"x")
            if p.stat().st_blocks * 512 > 65536:
                raise OSError("Sparse files are not supported on this test volume.")
        if shutil.disk_usage(root).free < required:
            raise OSError("Insufficient scratch space for this benchmark")
        generate(p, channels, rate, records, duration, sparse=sparse)
        meta["bytes"] = p.stat().st_size
        meta["record_bytes"] = core.read_header(p).record_size
        note_count = (records + 59) // 60
        for i in range(repeats):
            measure("header", lambda: batch(subject_id=f"TEST{i}"))
            doc = measure("open", lambda: AnnotationDoc.load(p))
            if len(doc.annotations) != note_count:
                raise RuntimeError("Unexpected note count")
            work = doc.annotations + [Annotation(Decimal(duration) * (records - 1), None, "END")]
            if measure("edit", lambda: doc.save(work)) != "in-place":
                raise RuntimeError("Expected an in-place edit")
            reread = AnnotationDoc.load(p)
            if reread.annotations[-1].text != "END":
                raise RuntimeError("The high-offset edit did not persist")
            reread.save([a for a in reread.annotations if a.text != "END"])
            del doc, work, reread
            if not sparse:
                copy = measure("verified_copy_and_scrub", lambda: batch(
                    make_copy=True, remove_annotations=True, verify_all=True))
                if copy.annotations_removed != note_count or core.count_annotations(
                        core.read_header(copy.output)):
                    raise RuntimeError("Scrubbed copy retained annotations")
                copy.output.unlink()
        if measure("scrub_in_place", lambda: batch(remove_annotations=True)).annotations_removed != note_count:
            raise RuntimeError("Unexpected removal count")
        if core.count_annotations(core.read_header(p)):
            raise RuntimeError("Scrubbed file retained annotations")
        if not sparse:
            doc = AnnotationDoc.load(p)
            work = [Annotation(Decimal(0), None, "Long note" * 17)]
            if measure("rewrite", lambda: doc.save(work)) != "rewrite":
                raise RuntimeError("Expected a verified rewrite")
        if sys.platform.startswith("linux"):
            import resource
            meta["peak_process_MiB"] = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1)
            meta["allocated_MiB"] = round(os.stat(p).st_blocks / 2048, 1)
    return {"dataset": meta, "median_ms": {k: statistics.median(v) for k, v in results.items()},
            "runs_ms": results}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profile", choices=PROFILES)
    parser.add_argument("--repeats", type=int, default=1)
    args = parser.parse_args()
    if args.repeats <= 0:
        parser.error("Specify at least one repeat")
    print(json.dumps(run(args.profile, args.repeats), indent=2))
