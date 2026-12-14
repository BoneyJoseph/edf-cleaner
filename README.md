# BNEL EDF Cleaner

**EDF/EDF+ de-identifier** — removes patient and recording details from the
header of every `.edf` file in a folder, for research data sharing.

Boney Joseph, M.B.B.S. | Bioelectronics Neurophysiology and Engineering Lab

---

## Before using version 2.2.3

Keep a separate backup. Close the acquisition software and wait for each recording to finish.
Start with **Create a de-identified copy**, **Use numbered copy names** and
**Verify all samples**. Select **Remove all annotations** only when the exported data
should omit events. The default retains annotations and overwrites files after confirmation.
Verify that the subject code, filenames, channel names, transducer and filter text,
recording time and any retained events are appropriate for the intended recipient.
A successful run checks file integrity within the selected scope. It cannot certify
that a recording is suitable for release.

## What it changes

| Part of the file | What happens |
|---|---|
| Patient field | Replaced with the subject ID. EDF+ defaults to unknown sex, birthdate and name. **Keep patient sex** retains M or F. **Keep age at recording** shifts the birthdate by the same number of days as the recording. Missing or invalid dates, age 90 or over, and a zero-day shift suppress the birthdate. A full shifted birthdate leaves 64 characters for the subject ID instead of 74. |
| Recording field (start date, hospital code, technician, equipment) | Cleared. EDF+ files get `Startdate <new date> X X X`, as the standard requires. |
| Start date | Set to **2000-01-01** (default) or the date you pick, for every file. |
| Start time | **Kept as is.** |
| EDF+ annotations | **Kept by default.** Removal cleans all physical annotation blocks and preserves validated record timing. It refuses malformed EDF+ timekeepers, inconsistent record counts and event-only recordings. A conventional annotation channel without an EDF+ marker is also scrubbed. |
| Reserved fields (header and per channel) | Cleared, because some systems store vendor text there. EDF+ files keep their `EDF+C` / `EDF+D` marker exactly, so continuous vs interrupted timing is preserved. |
| Channel names, units, ranges, filters, signal data | Channel definitions are preserved and checked. **Verify all samples** adds a full SHA-256 comparison of the recording data. |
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
  **Cancel** stops during planning or between files. An active write finishes first.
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
  into a temporary sibling. The editor verifies size, layout, timing, events and a SHA-256
  digest of all waveform bytes before replacement. Existing events keep their record
  associations, including pre-interval stimuli. New entries may use free space in other
  records. A rewrite needs enough free space for the complete new file.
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
  A missing continuous stamp is reconstructed only from consistent intact timestamps
  including the fractional start. Interrupted recordings with missing or overlapping
  timestamps and files with incomplete records are refused. Inspect damaged inputs
  separately and keep the original even when a repair succeeds.
* Cleaning is disabled while the editor is open, so a file is never changed by both.

By default the originals are **overwritten**, after a confirmation prompt. Tick
**Create a de-identified copy in the same folder** to keep them; you then get
`name_deid.edf` next to each file (the original keeps its own dates).

### High-density and high-rate EEG

Channel offsets come from the individual samples-per-record fields. The cleaner does
not resample, normalize, or decode waveform values. The existing header limit is 4,096
signals including annotation channels. There is no 4 kHz sampling-rate ceiling.
Tests cover 32, 128, 300, 320, 384 and 512 EEG channels at 4,000 to 8,192 Hz,
including a record larger than 8 MiB and a mixed-rate layout. The editor shows
microseconds for rates above 1,000 Hz and preserves original times during text-only
edits. The CSV seconds column retains the full stored decimal value. Always check the
specific acquisition format with your downstream reader.

The default overwrite reads and verifies headers without a waveform pass. Annotation
scans group small records and seek directly across wide waveform ranges. Continuous
timing is calculated on demand. An edit plans once on a worker, prepares only changed
blocks, compares their original contents and verifies the result from disk.
Memory for the editor still depends on record count, annotation count and text length.
Copies, full verification and rewrites must transfer the full recording. Network shares
can have very different seek latency and throughput.

### Write and verification safeguards

* The reviewed file list is frozen. Changes to a selected recording trigger a conflict.
  The execution path compares file identity, size, modification time and a header digest.
  OS locks coordinate participating writers. Always work on stable files. Uncooperative
  external writers and network filesystems can limit these protections.
* The cleaner checks physical coverage, accepts an unknown count of -1 and rejects
  mismatched counts. Only length-preserving removal can handle a short last annotation
  block after all waveform data, with a warning and validated EDF+ timing. No sample
  bytes are trimmed or padded to repair a partial recording.
* Batch planning encodes the proposed fixed headers, checks destination collisions
  and fails early on invalid shared options. Unreadable inputs are skipped in fixed mode.
  Each in-place scrub validates timekeepers before changing that file. Every removal
  compares the resulting annotation bytes across **all** records against the expected
  digest. In-place scrub plans spill sanitized blocks and hashes to temporary storage
  when needed. No raw identifier text is written to that log.
* Copies stream directly to unique temporary files. Removal writes cleaned annotation
  blocks there from the start. Verification precedes publication. Existing outputs
  are never overwritten. Windows uses no-overwrite rename. POSIX requires hard-link
  support on the destination volume. Numbered filenames start at 000001 per batch.
* **Verify all samples** compares SHA-256 digests of the expected and actual body.
  For in-place removal it compares waveform bytes and annotation bytes separately.
  Full checks add read time. An in-place editor write attempts to roll back changed
  annotation ranges on error and reports recovery failures. A power loss can still
  interrupt a write. Batch overwrite is not transactional. Check all failures marked
  as possibly changed against a backup.
* CSV export requires a separate .csv path and rejects aliases of the source. A CSV
  contains the text you export. Treat it as sensitive until reviewed.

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

Preview the chosen headers and destinations, then create verified, numbered copies.

```bash
edf-deid "D:/study/P07" -s P07 --copy --neutral-names --remove-annotations --verify-all --dry-run
edf-deid "D:/study/P07" -s P07 --copy --neutral-names --remove-annotations --verify-all
```

The dry run checks headers and output paths. It does not scan the record bodies.
Use `--shift` to keep dates spaced by the original day intervals or `--clear-time`
to set midnight. See the CLI help for all options. A failed preview or run returns a nonzero status.

## Development

```bash
pip install -e ".[test]"
pytest
```

The tests build synthetic EDF/EDF+ files byte by byte and also round-trip files
written by **pyedflib**, read back with **pyedflib** and **MNE**. `tests/test_gui.py`
drives the window itself (button states, scanning, Cancel, summaries); it needs a display,
so CI runs it on Windows and under Xvfb on Linux. No real recordings are used, and `.gitignore` blocks `*.edf` so none
can be committed by accident.

Run the synthetic benchmarks with `python tools/benchmark.py short --repeats 3`.
For a 4.5 GiB input use `large` with at least 11 GiB of free temporary storage.
The optional Linux `sparse-day` profile tests 24 hours of 384-channel offsets at
4,096 Hz using a sparse file. It omits copies and full rewrites. Set TMPDIR to
a suitable test filesystem. No production recordings are required.

The version comes from `src/edf_deid/__init__.py`. The Windows build runs a synthetic
320-channel scrub with the packaged executable, checks all samples and opens the GUI.
For a release push a matching version tag. The release job depends on both the Windows
build and the test matrix for that exact tagged commit.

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
