"""Command-line interface: `edf-deid FOLDER [options]`."""

from __future__ import annotations

import argparse
import sys
from datetime import date

from . import APP_NAME, __version__
from .core import (
    Options,
    check_year,
    find_edf_files,
    plan,
    run_batch,
    validate_subject_id,
)


def _date(text: str) -> date:
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise argparse.ArgumentTypeError("use YYYY-MM-DD") from None


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="edf-deid",
        description=f"{APP_NAME}: de-identify every .edf file in a folder.")
    p.add_argument("folder")
    p.add_argument("-s", "--subject-id", default="", help="replacement subject ID")
    p.add_argument("-d", "--date", type=_date, default=date(2000, 1, 1),
                   help="new recording date, YYYY-MM-DD (default 2000-01-01)")
    p.add_argument("--shift", action="store_true",
                   help="shift dates so the earliest file lands on --date and "
                        "the gaps between files are kept")
    p.add_argument("--clear-time", action="store_true",
                   help="also reset the start time to 00:00:00")
    p.add_argument("--remove-annotations", action="store_true",
                   help="remove EDF+ annotation text (record timing is kept)")
    p.add_argument("--keep-sex", action="store_true",
                   help="EDF+: keep the patient's sex (M/F)")
    p.add_argument("--keep-age", action="store_true",
                   help="EDF+: keep the exact age at recording by shifting the "
                        "birthdate with the recording date (90+ is removed)")
    p.add_argument("--verify-all", action="store_true",
                   help="also compare the entire recording body using SHA-256 (extra reads)")
    p.add_argument("--neutral-names", action="store_true",
                   help="with --copy, use recording_000001_deid.edf etc. instead of source names")
    p.add_argument("--copy", action="store_true",
                   help="write <name>_deid.edf next to each file instead of "
                        "overwriting the original")
    p.add_argument("-r", "--recursive", action="store_true",
                   help="include subfolders")
    p.add_argument("-n", "--dry-run", action="store_true",
                   help="show what would change, write nothing")
    p.add_argument("-y", "--yes", action="store_true",
                   help="don't ask before overwriting originals")
    p.add_argument("--version", action="version", version=__version__)
    return p


def main(argv: list[str] | None = None) -> int:
    a = build_parser().parse_args(argv)
    opts = Options(subject_id=a.subject_id, target_date=a.date,
                   date_mode="shift" if a.shift else "fixed",
                   clear_time=a.clear_time,
                   remove_annotations=a.remove_annotations,
                   keep_sex=a.keep_sex, keep_age=a.keep_age,
                   make_copy=a.copy, recursive=a.recursive, verify_all=a.verify_all,
                   neutral_names=a.neutral_names)
    try:
        validate_subject_id(opts.subject_id)
        check_year(opts.target_date)
        files = find_edf_files(a.folder, opts)
    except (ValueError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    if not files:
        print("No .edf files found.")
        return 1

    if a.dry_run:
        try:
            items, abort = plan(files, opts)
        except (ValueError, OSError) as e:
            print(f"error: {e}", file=sys.stderr)
            return 2
        if abort:
            print(f"ABORT {abort}", file=sys.stderr)
            return 2
        print("Header and destination preview only. Record contents have not been checked.")
        for i in items:
            if i.error:
                print(f"SKIP  {i.path.name}: {i.error}")
            else:
                kind = "EDF+" if i.header.is_edfplus else "EDF "
                print(f"OK    {i.path.name} [{kind}] -> {i.new_start:%Y-%m-%d %H:%M:%S}")
                if i.destination:
                    print(f"      Copy to {i.destination.name}")
                for warning in i.warnings:
                    print(f"WARN  {warning}")
        return 3 if any(i.error for i in items) else 0

    if not opts.make_copy and not a.yes:
        reply = input(f"Overwrite {len(files)} original file(s)? [y/N] ")
        if reply.strip().lower() not in ("y", "yes"):
            print("Cancelled.")
            return 1

    try:
        res = run_batch(a.folder, opts, files=files)
    except (ValueError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    if res.aborted:
        print(f"error: {res.aborted}", file=sys.stderr)
        return 2
    for f in res.files:
        if f.error:
            state = ("the file may be partly changed - check it" if f.changed
                     else "file left unchanged")
            print(f"FAIL  {f.source.name}: {f.error} ({state})")
        else:
            note = ""
            if f.annotation_channel and not opts.remove_annotations:
                note = "  (annotations kept - review them for names or dates)"
            elif f.annotations_removed:
                note = f"  ({f.annotations_removed} annotation(s) removed)"
            print(f"DONE  {f.output.name}{note}")
            for warning in f.warnings:
                print(f"WARN  {f.output.name}: {warning}", file=sys.stderr)
    print(f"{len(res.ok)} done, {len(res.failed)} failed.")
    return 0 if not res.failed else 3


if __name__ == "__main__":
    sys.exit(main())
