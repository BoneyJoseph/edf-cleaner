"""Command-line interface: `edf-deid FOLDER [options]`."""

from __future__ import annotations

import argparse
import sys
import re
import threading
import signal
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
        if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", text):
            raise ValueError
        return date.fromisoformat(text)
    except ValueError:
        raise argparse.ArgumentTypeError("use YYYY-MM-DD") from None


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="edf-deid", allow_abbrev=False,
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


def _report(text, *, file=None):
    """Keep each result on one terminal line, including unusual file names."""
    cleaned = "".join(ch if ch.isprintable() else f"\\u{ord(ch):04x}" for ch in text)
    print(cleaned, file=file)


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
        _report(f"error: {e}", file=sys.stderr)
        return 2
    if not files:
        _report("No .edf files found.")
        return 1

    if a.dry_run:
        try:
            items, abort = plan(files, opts)
        except (ValueError, OSError) as e:
            _report(f"error: {e}", file=sys.stderr)
            return 2
        if abort:
            _report(f"ABORT {abort}", file=sys.stderr)
            return 2
        _report("Header and destination preview only. Record contents have not been checked.")
        for i in items:
            if i.error:
                _report(f"SKIP  {i.path.name}: {i.error}")
            else:
                kind = "EDF+" if i.header.is_edfplus else "EDF "
                _report(f"OK    {i.path.name} [{kind}] -> {i.new_start:%Y-%m-%d %H:%M:%S}")
                if i.destination:
                    _report(f"      Copy to {i.destination.name}")
                for warning in i.warnings:
                    _report(f"WARN  {warning}")
        return 3 if any(i.error for i in items) else 0

    reviewed = None
    if not opts.make_copy and not a.yes:
        try:
            items, abort = plan(files, opts)
            if abort:
                _report(f"ABORT {abort}", file=sys.stderr)
                return 2
            reviewed = {it.path: it.header.revision for it in items if not it.error}
            for it in items:
                if it.error:
                    _report(f"SKIP  {it.path.name}: {it.error}", file=sys.stderr)
            if len(reviewed) != len(files):
                _report("Review the skipped files before overwriting. No changes made.", file=sys.stderr)
                return 3
            if sys.stdin is None or sys.stdout is None:
                _report("Confirmation unavailable. Use --copy or an interactive terminal.", file=sys.stderr)
                return 2
            reply = input(f"Permanently overwrite {len(files)} original file(s)? [y/N] ")
        except (EOFError, KeyboardInterrupt):
            reply = ""
        except (OSError, ValueError) as exc:
            _report(f"error: {exc}", file=sys.stderr)
            return 2
        if reply.strip().lower() not in ("y", "yes"):
            _report("Cancelled.")
            return 1

    # A terminal interrupt requests a safe stop; never tear down an active write.
    stop = threading.Event()
    interactive = threading.current_thread() is threading.main_thread()
    if interactive:
        previous = signal.signal(signal.SIGINT, lambda *_: stop.set())
    try:
        res = run_batch(a.folder, opts, files=files, reviewed=reviewed, should_stop=stop.is_set)
    except (ValueError, OSError) as e:
        _report(f"error: {e}", file=sys.stderr)
        return 2
    finally:
        if interactive:
            signal.signal(signal.SIGINT, previous)
    if res.aborted:
        _report(f"error: {res.aborted}", file=sys.stderr)
        return 2
    for f in res.files:
        if f.error:
            state = ("the file may be partly changed - check it" if f.changed
                     else "file left unchanged")
            _report(f"FAIL  {f.source.name}: {f.error} ({state})")
        else:
            note = ""
            if f.annotation_channel and not opts.remove_annotations:
                note = "  (annotations kept - review them for names or dates)"
            elif f.annotations_removed:
                note = f"  ({f.annotations_removed} annotation(s) removed)"
            _report(f"DONE  {f.output.name}{note}")
            for warning in f.warnings:
                _report(f"WARN  {f.output.name}: {warning}", file=sys.stderr)
    _report(f"{len(res.ok)} done, {len(res.failed)} failed.")
    if res.cancelled:
        _report("Cancelled. Completed files remain saved.", file=sys.stderr)
        return 130
    return 0 if not res.failed else 3


if __name__ == "__main__":
    sys.exit(main())
