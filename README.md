# BNEL EDF Cleaner

**EDF/EDF+ de-identifier** — removes patient and recording details from the
header of every `.edf` file in a folder, for research data sharing.

Boney Joseph, M.B.B.S. | Bioelectronics Neurophysiology and Engineering Lab

---

## What it changes

| Part of the file | What happens |
|---|---|
| Patient field (MRN, sex, birthdate, name) | Replaced with your **Subject ID** (or `X`). Sex and birthdate are removed (`X`) unless you tick: **Keep patient sex** and/or **Keep age at recording** (EDF+ only). Age is kept by moving the birthdate by the same number of days as the recording date, so the age stays exact but the real birthdate is hidden. Ages 90 and over are always removed. |
| Recording field (start date, hospital code, technician, equipment) | Cleared. EDF+ files get `Startdate <new date> X X X`, as the standard requires. |
| Start date | Set to **2000-01-01** (default) or the date you pick, for every file. |
| Start time | **Kept as is.** |
| EDF+ annotations | **Kept as is** (the app reports how many there are). Optional: **Remove all EDF+ annotations**. Record timing stamps are kept, so the file stays valid. |
| Signal data, channel labels | Never changed. |
| Windows file dates | Created / modified / accessed are set to the moment the file was de-identified, so they no longer hint at the recording date. |

By default the originals are **overwritten**, after a confirmation prompt. Tick
**Create a de-identified copy in the same folder** to keep them; you then get
`name_deid.edf` next to each file (the original keeps its own dates).

### Safety checks (new in v2)

* Every file is checked first (version field, header size, signal count). Files that
  aren't valid EDF (BDF, a renamed zip, a truncated header) are **skipped and left
  untouched**, and listed at the end.
* All header fields are written as fixed-width ASCII bytes, so a field can never spill
  into the next one. Non-ASCII or too-long Subject IDs are refused before anything is
  written.
* After writing, the header is read back and compared byte by byte.
* Copies are written to `*.part` first and renamed only when complete.
* When removing annotations, every record is checked before the first byte is written,
  so a malformed file is skipped rather than left half-cleaned.

## Download (Windows)

Download `BNEL-EDF-Cleaner-<version>-windows.zip` from **Releases** (or from the
latest **Actions → Build Windows app** run). Unzip it anywhere and run
`BNEL EDF Cleaner.exe`. Keep the whole folder together.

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
written by **pyedflib**, read back with **pyedflib** and **MNE**. No real recordings are
used, and `.gitignore` blocks `*.edf` so none can be committed by accident.

Releases: bump `version` in `pyproject.toml` and `src/edf_deid/__init__.py`, then
`git tag v2.x.y && git push --tags`. GitHub Actions builds the Windows zip and attaches
it to the release.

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
