"""Per-user desktop preferences. Never serialize a batch, subject or file path."""

from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path

from . import APP_NAME, storage
from .core import check_year


@dataclass(frozen=True, slots=True)
class Preferences:
    make_copy: bool = False
    neutral_names: bool = True
    verify_all: bool = False
    recursive: bool = False
    shift: bool = False
    clear_time: bool = False
    remove_annotations: bool = False
    keep_sex: bool = False
    keep_age: bool = False
    target_date: date = date(2000, 1, 1)


def settings_path() -> Path:
    """Keep settings separate from the install directory and recording folders."""
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA", ""))
        if not base.is_absolute():
            base = Path.home() / "AppData" / "Local"
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", ""))
        if not base.is_absolute():
            base = Path.home() / ".config"
    return base / APP_NAME / "preferences.json"


def load() -> Preferences:
    path = settings_path()
    try:
        with storage.open_regular(path) as stream:
            raw = stream.read(4097)
    except FileNotFoundError:
        return Preferences()
    if len(raw) > 4096:
        raise ValueError("Oversized preferences file")
    try:
        data = json.loads(raw.decode("utf-8"))
    except RecursionError as exc:
        raise ValueError("Invalid preferences file") from exc
    if not isinstance(data, dict) or type(data.get("version")) is not int or data["version"] != 1:
        raise ValueError("Unknown preferences format")
    # Only the explicit fields above are eligible. Never coerce strings like
    # "false" to True, or silently enable a partial set of cleaning options.
    values = asdict(Preferences())
    for key in values:
        value = data.get(key)
        if key == "target_date":
            if not isinstance(value, str):
                raise ValueError("Invalid replacement date")
            day = date.fromisoformat(value)
            check_year(day)
            if day.isoformat() != value:
                raise ValueError("Invalid replacement date")
            values[key] = day
        elif type(value) is bool:
            values[key] = value
        else:
            raise ValueError("Invalid cleaning option")
    return Preferences(**values)


def save(settings: Preferences) -> None:
    """Replace a complete file atomically. A failed write preserves the old one."""
    path = settings_path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        storage.check_regular(path.lstat(), writable=True)
    except FileNotFoundError:
        pass
    data = asdict(settings)
    data["target_date"] = settings.target_date.isoformat()
    raw = (json.dumps({"version": 1, **data}, indent=2) + "\n").encode("utf-8")
    with storage.temporary_sibling(path) as (tmp, stream):
        storage.write_exact(stream, raw)
        storage.sync(stream)
        stream.close()
        os.replace(tmp, path)
