# BNEL EDF Cleaner 2.3.1

Prepare research copies of EDF and EDF+ EEG recordings. The Windows app and command line run locally. The annotation editor can edit individual recordings and export the events shown in the table.

Boney Joseph, M.B.B.S. | Bioelectronics Neurophysiology and Engineering Lab

**Keep an independent backup and close the acquisition software before use.** Work in an access-controlled folder. Review every output before sharing it. Successful file checks cannot establish that a recording is free of identifiers. See the [2.3.0 audit, validation results and limits](docs/AUDIT-2.3.0.md).

## Windows

Download the versioned artifact from a successful [Build Windows app](https://github.com/BoneyJoseph/edf-cleaner/actions/workflows/build-windows.yml) run on main. Actions downloads expire and can require a GitHub login. Extract the artifact, compare the inner ZIP against the accompanying SHA-256 checksum, then extract that ZIP. Keep the entire versioned folder together and launch **BNEL EDF Cleaner.exe**. Python is bundled.

### Desktop preferences

**Overwrite originals is the first-run default.** The app asks for confirmation before cleaning and selects **No** by default. Turn on **Create copies** to preserve the originals. **Use numbered names** is preselected for copies and can be changed independently.

The desktop remembers all nine checkboxes and the last valid replacement date for your account, even if you close the app without running a batch. It starts each session with an empty file selection and Subject ID. The preferences file excludes paths, identifiers, recording metadata, annotations and results. **Clear** removes the current selection and results while keeping your preferences.

Windows stores these choices in `%LOCALAPPDATA%\BNEL EDF Cleaner\preferences.json`. On macOS the folder is `~/Library/Application Support/BNEL EDF Cleaner`. On Linux it is `BNEL EDF Cleaner` under the XDG configuration directory (normally `~/.config`). To reset, close the app and remove only its `preferences.json` file. If preferences cannot be read the window warns you and shows the first-run defaults. Review the output mode before continuing.

### First run

1. Click **Choose folder** or **Select files**. You can also drop one folder or a group of EDF files. Folder scans include subfolders only when requested. **Add files** appends to the scanned list. A specific file selection stays fixed until you change it.
2. Check **Review files** for paths, skipped files and sizes. Ctrl or Shift selects multiple rows. **Remove selected** and **Clear** leave the files on disk. Folder scans in copy mode exclude existing names ending in `_deid.edf`. Review again after changing mode.
3. Use a study code for **Subject ID** or leave it blank. Pick a date from 1985 through 2084. **Keep date intervals** moves the earliest included recording to that date and shifts the others by the same number of days. Without it every file gets the chosen date.
4. Decide whether to remove annotations or reset the clock. Both are retained by default. Choose whether to overwrite or create copies. Enable **Verify all samples** for an independent read of the full output. It adds I/O and is off by default.
5. Review the confirmation, then run **Clean**. **Cancel** stops preparatory work or a staged copy at a safe point. An active in-place commit finishes first. Already completed files remain saved.
6. Inspect **Last results** for warnings, failures, skipped inputs and output names. The list lasts until another run, Clear or exit. **Open folder** is available for a single location. Only transfer the reviewed outputs. The folder also contains the unmodified inputs when creating copies.

### What changes

| Field | Cleaning behavior |
|---|---|
| Patient | A printable ASCII study code of up to 74 characters replaces the identifying field. EDF+ uses unknowns for other subfields by default. The name is always removed. |
| Optional EDF+ demographics | **Keep sex** retains M or F. **Keep age at recording** shifts a usable birthdate by the same date offset. Invalid dates, a zero shift or age 90 and above suppress the birthdate. A shifted birthdate allows up to 64 characters for the code. |
| Recording | Removes local recording details. EDF+ uses the new date and unknown codes. |
| Date and clock | Defaults to 2000-01-01 and the original clock. **Set time to midnight** clears the clock. An unreadable time falls back to midnight with a warning when retaining time. |
| Reserved text | Clears fixed and signal reserved fields while preserving the EDF+C or EDF+D marker. |
| Annotation channels | **Remove annotations** clears event text across recognized channels and verifies the remaining timing. Unsupported or ambiguous layouts can stop processing. |
| Signals | Preserves waveform bytes, channel names, transducer text, units, ranges and filters. Those text fields can contain identifiers. |
| Paths and file dates | Numbered copies start at `recording_000001_deid.edf` in each batch, beside the source. With numbering off the stem is retained. Cleaning attempts to reset file times, including Windows creation time. Check warnings and filesystem metadata independently. |

A copy with an existing destination stops planning. Move prior outputs to a separate protected location before repeating the batch. Disabling **Create copies** permanently changes the selected originals after confirmation. It can also bring previous outputs into a folder scan.

### Annotation editor

**Annotations…** opens a single file. Saving in this window changes that file directly, regardless of the batch copy setting. Edit a working copy. Editing by itself does not remove identifying metadata.

- Sort by column and filter text with Ctrl+F. Use Ctrl+A to select all shown, Delete to remove, Enter to edit, and Ctrl+S to save. Revert discards unsaved changes. Closing prompts for pending changes.
- Enter onset and offset using clock time and day, or specify duration. A same-day offset before onset rolls into the next day. Editing only text preserves the exact original timing. Check day boundaries and gaps in interrupted recordings.
- **Export CSV…** includes the currently displayed rows in table order, including unsaved changes. Formula-like text receives a protective apostrophe. Treat the CSV as confidential.
- When edits fit, only changed annotation ranges are written. Otherwise a verified replacement requires space for a full file. Adding events to plain EDF can convert it to EDF+. The editor refuses conversions that would silently discard unsupported metadata.
- Saving a damaged recording can discard unreadable annotation content. Review the warning and retain the original. Missing continuous stamps can only be inferred from consistent intact timing. Missing or conflicting discontinuous timing and incomplete records are refused.

## High-density recordings and recovery

Offsets use each channel's samples per record. There is no 4 kHz rate ceiling or resampling. The header limit is 4,096 signals including annotation channels. Synthetic tests span 32–512 EEG channels and 4,000–8,192 Hz, including mixed rates. Validate the acquisition software's own export with your downstream reader.

Header work and sparse annotation reads avoid decoding the waveform. Full copies, rewrites and verification transfer recording data. Memory for editing still grows with annotation volume. During an in-place clean the app keeps a compressed recovery journal in memory, capped at 64 MiB. Use copy mode if that limit is reached.

A power failure or an uncooperative writer can interrupt an in-place edit. Compare any file marked **Check file** to the backup before further use. File locks, available-space checks and rename behavior depend on filesystem support. The batch is not a single transaction.

## Source and command line

Use Python 3.10 or later with Tk. Install from the repository root in a virtual environment.

```bash
python -m pip install .
edf-cleaner
edf-deid --help
edf-deid "D:/study/P07" -s P07 --copy --neutral-names --remove-annotations --verify-all --dry-run
edf-deid "D:/study/P07" -s P07 --copy --neutral-names --remove-annotations --verify-all
```

The CLI ignores desktop preferences and uses overwrite mode when `--copy` is omitted. It requires confirmation unless `--yes` is supplied. Use `--shift` with `--date YYYY-MM-DD` for relative dates and `--clear-time` to reset the clock. Dry run checks headers and destinations only. Inspect warnings and the exit status before using the outputs. Terminal output may contain source paths.

## Development and builds

```bash
python -m pip install -e ".[test,icon]"
python -m coverage run --branch --source=edf_deid -m pytest -q -rs
python -m coverage report -m
python tools/benchmark.py short --repeats 3
```

Run Tk tests with a display or prepend `xvfb-run -a` on Linux. The `large` benchmark needs at least 11 GiB of temporary space. The optional Linux `sparse-day` profile exercises 24-hour offsets without full copies. Use only synthetic data for development and CI.

The version comes from `src/edf_deid/__init__.py`. CI tests Linux and Windows on Python 3.10 and 3.12. The Windows job extracts the distributable, checks a high-density round trip with the packaged EXE, confirms the version and captures the app window. Only a matching version tag can trigger the release job, which depends on the build and test matrix. The legacy launcher delegates to the current GUI. The previous writer remains in history.

The white theme uses scalable controls and Segoe UI on Windows. Regenerate the control assets with `python packaging/theme/make_theme.py`. To repack the two-line EDF CLEANER master for Windows and Tk, run `python packaging/icon/make_icon.py`. The ICO includes ten sizes from 16 to 256 pixels.
