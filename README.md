# BNEL EDF Cleaner

**EDF/EDF+ de-identifier** — removes patient and recording details from the
header of every `.edf` file in a folder, for research data sharing.

Boney Joseph, M.B.B.S. | Bioelectronics Neurophysiology and Engineering Lab

---

## What it changes

| Part of the file | What happens |
|---|---|
| Patient field (MRN, sex, birthdate, name) | Replaced with your **Subject ID** (or `X`). Sex and birthdate are removed (`X`) unless you tick: **Keep patient sex** and/or **Keep age at recording** (EDF+ only). Age is kept by moving the birthdate by the same number of days as the recording date, so the age stays exact but the real birthdate is hidden. Ages 90 and over are always removed. With several recordings of one patient, each file's age is exact, but the shifted birthdates differ slightly between files (by the days between recordings). |
| Recording field (start date, hospital code, technician, equipment) | Cleared. EDF+ files get `Startdate <new date> X X X`, as the standard requires. |
| Start date | Set to **2000-01-01** (default) or the date you pick, for every file. |
| Start time | **Kept as is.** |
| EDF+ annotations | **Kept as is** (the app tells you which files have annotation channels; hand-typed text can contain names or dates). Optional: **Remove all annotations**. Record timing stamps are kept, so the file stays valid. Any channel named `EDF Annotations` is handled, even in files whose exporter forgot the `EDF+C` marker, and also in a last record cut short by truncation. |
| Reserved fields (header and per channel) | Cleared, because some systems store vendor text there. EDF+ files keep their `EDF+C` / `EDF+D` marker exactly, so continuous vs interrupted timing is preserved. |
| Channel names, units, ranges, filters, signal data | **Never changed.** Checked byte for byte after every file. |
| Windows file dates | Created / modified / accessed are set to the moment the file was de-identified, so they no longer hint at the recording date. |

### Using the app

* **Choose files:** drag a folder onto the window, or use **Import folder** (one folder, with
  optional subfolders). **Add files** picks individual `.edf` files.
* The **Source** card checks the headers right away: how many files, EDF+ vs EDF, and a
  ⚠ count of files that can't be read (hover or click it for the reasons). Keep sex /
  age grey out when the selection has no EDF+ files; Remove annotations greys out when
  no file has an annotation channel.
* The main button, **Clean** (as in BNEL Dicom Cleaner), says exactly what will happen
  ("Clean 12 files" / "Clean 12 files as copies"). While it runs, the button becomes
  **Cancel** with a spinner beside it, and the status bar shows "Cleaning 3 of 12…".
  **Cancel** stops between files, so no file is left half-written.
  **Open folder** opens the folder in Explorer.
* Look and banner match BNEL Dicom Cleaner: light theme, sage accent, and the
  "Research use only · Not a certified de-identification tool" banner.

### Annotations editor

**Annotations…** opens one recording's EDF+ annotations in a table (clock time, time from
start, duration, text):

* **Sort** by any column, **filter** by text, and **select** several rows (Ctrl/Shift, or
  **Select all shown** after filtering, e.g. all "Spike detected" auto-detections), then
  **Delete**.
* **Add… / Edit…**: text, onset and offset as clock time with a day picker (recordings
  can span midnight), or a duration in seconds; offset and duration update each other.
  Use it for seizure onset, offset and duration, or to remove identifiers from a text.
* Nothing is written until **Save**; **Revert** discards unsaved changes. **Export CSV…**
  saves the list (e.g. as a record of what was changed); if the place can't be written
  to, the editor says so.
* **Saving** normally changes only the annotation bytes, in place, and leaves signal
  data untouched. If no record has room for a new or longer annotation, or the file has
  no annotation channel (plain EDF, which then becomes EDF+), the whole file is rewritten
  into a new file, checked (annotations re-read, every signal byte compared), and only
  then replaces the original. A rewrite grows the annotation space only as much as
  needed: a burst of entries that doesn't fit its own record spills into nearby records
  (EDF+ allows annotations in any record), so the file stays close to its original size.
* Existing annotations are saved as they are, even unusual ones (empty text, past the
  end of the recording); only entries you add or change are checked. Editing just the
  text keeps the original onset and duration exactly.
* An offset earlier than the onset on the same day is taken as the next day (an event
  that runs past midnight).
* Large files open in the background with a spinner, so the main window stays usable.
* Closing the editor, or the main window, with unsaved changes asks **Save / Don't save /
  Cancel**; closing while a save is running waits for it to finish.
* Annotation data that can't be read is **removed on saving** (the editor says how many
  records are affected); readable annotations, record time stamps and EEG data are kept.
  Damaged time stamps in continuous recordings are rebuilt; interrupted (EDF+D)
  recordings with damaged time stamps are refused.
* Cleaning is disabled while the editor is open, so a file is never changed by both.

By default the originals are **overwritten**, after a confirmation prompt. Tick
**Create a de-identified copy in the same folder** to keep them; you then get
`name_deid.edf` next to each file (the original keeps its own dates).

### Speed

With annotations kept (the default) and overwrite mode, only the header is written:
about 5 disk requests per file, however long the recording (like the original app).
**Remove all annotations** has to read every data record once, in large sequential
chunks (EDF+ keeps annotations inside every record, with no index). The annotations
editor reads the file once when it opens; saving writes only the changed annotation
bytes and verifies them by reading back just those bytes, so a save is near-instant
even for long recordings. **Create a copy** has to copy the whole file first, so it takes as long as
copying the file in Explorer.

### Safety checks (new in v2)

* Every file is checked first (version field, header size, signal count). Files that
  aren't valid EDF (BDF, a renamed zip, a truncated header) are **skipped and left
  untouched**, and listed at the end.
* All header fields are written as fixed-width ASCII bytes, so a field can never spill
  into the next one. Non-ASCII or too-long Subject IDs are refused before anything is
  written.
* After writing, the header is read back and compared byte by byte, including the
  channel definitions.
* Copies are written to `*.part` first and renamed only when complete; a copy that fails
  its check is deleted, so no unfinished copy is left behind.
* When removing annotations, every record is checked before the first byte is written,
  so a malformed file is skipped rather than left half-cleaned.
* The final summary separates files that failed **before** anything was written (left
  unchanged) from the rare case of a failure **after** writing had started in overwrite
  mode (flagged as "may be partly changed - check these files").

## Download (Windows)

Download `BNEL-EDF-Cleaner-<version>-Windows-x64.zip` from the latest
**Actions → Build Windows app** run (kept for 3 days), or from **Releases** once a version
has been tagged. The `.sha256` file next to
it holds the checksum. Unzip it anywhere (it contains a `BNEL EDF Cleaner <version>`
folder) and run `BNEL EDF Cleaner.exe`. Keep the whole folder together. The exe's
Properties → Details show the version. Each build also starts the app on a Windows
machine and saves a screenshot (artifact `windows-screenshot`).

> It ships as a folder, not a single exe. A single exe has to unpack itself into
> `%TEMP%\_MEI…` every time it starts. On managed PCs antivirus often blocks the
> clean-up, which causes the *"Failed to remove temporary directory"* warning that v1
> showed. The folder version never unpacks anything, so the warning can't appear.

## Run from source

```bash
pip install .
edf-cleaner                 # GUI
edf-deid FOLDER --help      # command line
```

Command-line example (dry run first, nothing is written):

```bash
edf-deid "D:/study/P07" -s P07 -d 2000-01-01 --dry-run
edf-deid "D:/study/P07" -s P07 -d 2000-01-01 --keep-sex --keep-age
```

Same options as the app: `--keep-sex`, `--keep-age`, `--remove-annotations`, `--copy`,
`--recursive`, plus `--dry-run` and `-y` (skip the overwrite prompt). Command line
only, for special cases: `--shift` (move all files by the same number of days so the
gaps between recordings are kept) and `--clear-time`.

## Development

```bash
pip install -e ".[test]"
pytest
```

The tests build synthetic EDF/EDF+ files byte by byte and also round-trip files
written by **pyedflib**, read back with **pyedflib** and **MNE**. `tests/test_gui.py`
drives the window itself (button states, scanning, Cancel, summaries); it needs a display,
so it runs on the Windows test machines and is skipped on Linux (run it locally with
`xvfb-run pytest`). No real recordings are used, and `.gitignore` blocks `*.edf` so none
can be committed by accident.

**Version:** set only in `src/edf_deid/__init__.py` (the package reads it from there).
**Release:** `git tag v2.x.y && git push --tags`; GitHub Actions builds the Windows zip and
attaches it with its checksum to a Release.

**Build tools** are pinned in `packaging/requirements-build.txt`, and the GitHub Actions
steps are pinned to exact commits, so builds only change when this repo changes. Only the
release job has permission to write to the repo.

## Theme

`src/edf_deid/theme.py` is a ttk theme with BNEL Dicom Cleaner's colours, radii and
fonts (Segoe UI). The rounded controls and command icons are images rendered by
`packaging/theme/make_theme.py` for 100/125/150/200 % display scaling:

```bash
pip install ".[icon]"
python packaging/theme/make_theme.py
```

## Icon

Same family as BNEL Dicom Cleaner: black tile, white low-poly wireframe head
(the same head shape), heavy white lettering, rounded Windows 11 tile with a grey
rim. EEG traces replace the MRI brain. 128–256 px show the full artwork with
lettering; 16–64 px use a simplified head-only version that stays readable.

Regenerate (needs Pillow, numpy, scipy and the Montserrat ExtraBold font):

```bash
pip install ".[icon]"
python packaging/icon/make_icon.py
```

This writes `packaging/icon/icon-art.png` and `src/edf_deid/assets/app-icon.ico` + PNGs.

## What was wrong with v1

`legacy/edf_deidentifier_v1.py` is kept for reference. Its problems:

1. It opened the binary file in UTF-8 text mode. A Subject ID with é/ü became more bytes
   than characters and shifted every later header field (a corrupt file).
2. `'%-80s'` pads but doesn't truncate, so IDs over 80 characters overwrote the
   recording and date fields.
3. It didn't check that a `.edf` file really was EDF before overwriting it.
4. It wrote blank patient/recording fields into EDF+ files, which breaks the EDF+
   standard.
5. It left the original creation date on overwritten files.
6. The calendar allowed years up to 2199, but EDF stores a 2-digit year (1985–2084).
