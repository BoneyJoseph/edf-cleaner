# EDF Cleaner 2.3.0 audit

December 25, 2026 · Baseline [baf4f3a](https://github.com/BoneyJoseph/edf-cleaner/tree/baf4f3a8435a36f13e9e886512a5d7bb354ef1e5) · [Changes and build checks](https://github.com/BoneyJoseph/edf-cleaner/pull/2)

The priority was to avoid changing the wrong recording, silently losing waveform samples or timing, or releasing a copy with unexpected identifiers. Review included the package, entry points, editor, GUI callbacks and dialogs, auxiliary scripts, assets, tests and GitHub workflows. The source inventory at the end gives individual definitions. A function listed there can still have untested branches. The tests use synthetic recordings only.

## Findings and changes

| Risk | What changed | Evidence in tests |
|---|---|---|
| High · Partial writes or failed verification could leave an original damaged | Desktop opens in numbered-copy mode. Before an in-place clean the app saves both old and replacement ranges in a compressed memory journal. A failed write includes the partially attempted range in recovery. The app flushes and reads the result back. Ambiguous recovery gets a separate warning. | test_integrity, test_scale |
| High · Wrong input after review | File lists and options are frozen for a run. The code checks size, identity, metadata and header bytes, and rechecks before publication. Confirmation cannot silently add files. Windows compares named paths and open files using independent handles, fixing false conflicts seen on Python 3.12. | test_integrity, test_desktop, test_scale |
| High · File aliases, accidental replacement or partial output | Reject special files and recording symlinks. Avoid recursion through child links and junctions. Block in-place writes to hard-linked files. Detect duplicate identities, invalid suffixes and destination collisions before mutation. Stage in the destination folder and publish copies without overwriting an existing name. | test_integrity, test_editor_integrity, test_scale |
| High · Incomplete or misleading EDF exports | Bound headers, check sample counts, duration and physical extent, distinguish unknown record counts and reject ambiguous markers and annotation-like channel labels. A narrow exception allows a length-preserving scrub of a short final annotation after all waveform bytes. | test_core, test_regressions, test_integrity |
| High · Event loss, timing drift and damaged secondary channels | Parse signed times with bounded decimal precision. Validate continuous and discontinuous timelines. Keep grouped texts, fractional times, event multiplicity and original record associations. Verify rewritten headers, event blocks, timing, layout and waveform digest before replacement. | test_annotations, test_editor_integrity, test_scale |
| High · Sensitive data in retained metadata or CSV | Review screen explains retained fields. Unknown patient subfields are used by default. Explicit clock reset is available. CSV export rejects source aliases and changed destinations, stages a complete file and escapes formula-like text. The app keeps batch results in memory. | test_core, test_editor_ui, test_desktop |
| Medium · Large batches could exhaust a destination or stall the UI | Preflight sums copy sizes per destination volume when space is available to query. Stream signal bytes, seek over large spans for annotation scans, load review rows in slices and move file work off the UI thread. Cancellation is checked during long reads and before commit. | test_integrity, test_editor_integrity, test_gui |
| Medium · Unsafe defaults, unclear errors or outdated shortcuts | Warnings identify skipped, failed, cancelled and possibly changed files separately. The CLI rejects abbreviated options and invalid calendar dates. The old text writer now launches the maintained app. | test_gui, test_desktop, test_regressions |
| Medium · Packaging could differ from source tests | Run the actual extracted EXE on synthetic data, verify its version and window bounds, restrict the screenshot to the app, and include a ZIP checksum. The test and build jobs use read-only repository permissions, pinned actions, timeouts and checkout without persisted credentials. | packaging/check_frozen.py, ci.yml, build-windows.yml |

## User interface review

| Surface | Controls and behaviors covered |
|---|---|
| Main frame | Two-line icon, app name and version, research warning, light surfaces, readable focus and disabled states, scaling, taskbar-aware placement, small-screen scroll fallback, progress, status and credit line. |
| Recordings | Typed path, folder chooser, explicit selection, drag and drop without move, append, include subfolders, drag fallback when unavailable, file count and size, unreadable count, Clear, Review files and removal from the selection. A new scan supersedes stale results. |
| Review and results | Full source paths, status and detail, scrollable selected-row text, multi-select, Delete, Close, Escape and incremental population. Last results retains skipped and unattempted rows. Open folder requires a common location. |
| Identity and dates | Subject ID byte limit and invalid states, paste menu, manual date input, year boundaries, leap day, calendar navigation, keep intervals, reset time, remove annotations, keep sex and keep age. Inapplicable options are disabled. |
| Output | Create copies, numbered names, optional full verification, mode-specific warning and file count. Confirmation describes scope. Cancel and close guard active writes. Cleaning is disabled while an editor is active. |
| Annotation table | Recording information and rates, filtering, sorting, multi-selection, selection count, keyboard shortcuts, reveal edited events, add, edit, delete, revert, save, export, cancellation, reload and close with unsaved work. |
| Event dialog | Day and clock entry, fractional precision, linked offset and duration, crossing midnight, invalid times or text, Enter and Escape. Untouched timing is retained during text-only edits. |
| CSV and system dialogs | Export only rows currently shown, preserve table order and full decimal seconds, handle conflicts, failed writes and cancellation. Confirmation defaults protect originals. Native shell and file chooser behavior can vary by Windows policy. |

## Scale and integrity checks

The automated suite includes 32–512 channels, rates of 4,000–8,192 Hz, mixed sampling rates, multiple annotation channels and records larger than 8 MiB. Independent reader tests use pyEDFlib and MNE. The executable check uses 320 channels at 4,096 Hz and compares each waveform span, each timekeeper, cleaned header and unchanged source.

Local synthetic Linux measurements during the audit used 384 EEG channels at 4,096 Hz. Times are observations from one run per profile. Filesystem caching, storage, antivirus, operating system and network speed can change them substantially.

| Profile | Data | Observed time | Peak process RSS |
|---|---|---|---|
| large | 4,832,121,344 bytes, 1,536 one-second records | Verified copy with scrub 23.63 s, annotation rewrite 21.47 s, in-place scrub without a full waveform pass 41.7 ms | 36.9 MiB |
| dense | 403,735,040 bytes, 8,192 short records | Verified copy with scrub 1.07 s, rewrite 2.56 s | 33.2 MiB |
| sparse-day | 86,400 records, 271,801,366,016 logical bytes, 347.5 MiB allocated | Open annotations 0.57 s, scrub in place 0.93 s | 28.8 MiB |

The sparse profile checks long-duration offsets. It does not transfer an entire day of samples. Reproduce with the [development commands](../README.md#development-and-builds) and the corresponding benchmark profile. Each CI test job prints statement and branch coverage. A passing run still leaves native dialogs, exceptional paths and some callbacks outside automated execution.

## Boundaries and remaining risks

- The app changes specified EDF fields. It does not search waveform content, channel labels, transducer or filter descriptions, surrounding folders, external metadata, alternate streams or retained events for identifiers. Inspect the actual export set. Study codes, shifted dates, age and clock time can still be identifying. No regulatory certification is implied.
- A dry run checks headers and destinations only. Full sample verification is optional for cleaning. An in-place annotation edit checks affected ranges. An editor rewrite compares all non-annotation bytes in the body. Keep a separate backup, particularly when editing a damaged recording.
- Cooperative locks cannot protect against every outside writer. Windows needs a close before replacing the original during an editor rewrite. Use a private, stable directory. Test specific shares, cloud sync and restrictive ACLs before use. A failed process can leave sensitive temporary files. Windows files inherit folder permissions. A POSIX replacement uses private staging permissions. Replacing a file can change access controls and other filesystem metadata.
- The in-place cleaner journal stays in memory with a 64 MiB compressed limit. It cannot recover after power loss or a forced exit. Existing completed files persist if a later file fails. Copy mode needs space for whole outputs. The annotation editor holds changed blocks in memory and its costs grow with event count and size.
- Supported limits include 4,096 signals, 8 MiB per annotation channel per record, a 200,000 text-separator guard per edited block and 64 bytes per unsigned annotation time component. BDF, ambiguous timing, destructive event-only scrubs and lossy plain-EDF conversions are refused. Special vendor variants need validation with the acquiring reader.
- Review in an authorized environment using representative copies before processing a study. Compare channel count, per-channel sample counts and rates, gap times, annotation timing, identifiers and retained fields with a trusted reader. Network outages, power interruptions, every display scale, managed desktops and every acquisition system were not reproduced.

Format references include the [EDF specification](https://www.edfplus.info/specs/edf.html) and [EDF+ specification](https://www.edfplus.info/specs/edfplus.html). The checks above describe this implementation's scope.

## Source inventory

The 2.3.0 application and supporting Python scripts contain 296 named function definitions and 53 lambda expressions, counted from the Python syntax tree. The lists include methods and nested definitions. Test fixtures and test cases are separate.

### [src/edf_deid/__init__.py](../src/edf_deid/__init__.py)

0 named definitions and 0 lambdas. Module-level code only.

### [src/edf_deid/__main__.py](../src/edf_deid/__main__.py)

1 named definition and 0 lambdas.

- **Module** · `main`

### [src/edf_deid/annot_gui.py](../src/edf_deid/annot_gui.py)

53 named definitions and 15 lambdas.

- **Module** · `_format_ticks`, `fmt_elapsed`, `fmt_duration`, `start_of_day_seconds`, `fmt_clock`, `parse_time`, `_duration`, `_csv_text`, `_export_csv`
- **AnnotationDialog** · `__init__`, `_days`, `_set_point`, `_get_point`, `_fields`, `_link`, `_ok`
- **AnnotationDialog.__init__** · `label`, `point`
- **AnnotationEditor** · `__init__`, `_update_info`, `_first_fill`, `destroy`, `_shortcut`, `_focus_filter`, `_double_click`, `_matches`, `_key`, `_filter_changed`, `_sort_by`, `_refresh`, `_selected`, `_update_state`, `_mark`, `_reveal`, `_add`, `_edit`, `_delete`, `_select_all`, `_revert`, `_reload`, `_export`, `_save`, `_stop`, `_background`, `_confirm`, `_poll`, `_close`
- **AnnotationEditor.__init__** · `icon`
- **AnnotationEditor._update_info** · `hz`
- **AnnotationEditor._refresh** · `page`
- **AnnotationEditor._save** · `confirm`, `progress`
- **AnnotationEditor._background** · `run`

### [src/edf_deid/annotations.py](../src/edf_deid/annotations.py)

43 named definitions and 4 lambdas.

- **Module** · `_checkpoint`, `fmt_seconds`, `_num`, `clean_text`, `parse_block`, `_entries`, `_retained`, `_read_ranges`
- **TAL** · `to_bytes`
- **Block** · `to_bytes`, `used`
- **Annotation** · `tal`, `signature`
- **_Starts** · `__init__`, `__len__`, `__getitem__`, `__eq__`
- **_Blocks** · `__init__`, `__len__`, `__getitem__`, `store`, `capacity`
- **_read_ranges** · `signals`
- **AnnotationDoc** · `load`, `start`, `sample_rates`, `display_digits`, `length`, `clock`, `validate`, `plan`, `save`, `_commit_ranges`, `_stamp`, `_clock_tal`, `_pack`, `_convert_header`, `_rewrite`
- **AnnotationDoc.plan** · `editable`, `candidates`
- **AnnotationDoc._pack** · `fits`
- **AnnotationDoc._rewrite** · `replacement`, `report`

### [src/edf_deid/cli.py](../src/edf_deid/cli.py)

4 named definitions and 1 lambda.

- **Module** · `_date`, `build_parser`, `_report`, `main`

### [src/edf_deid/core.py](../src/edf_deid/core.py)

60 named definitions and 0 lambdas.

- **WriteFailure** · `__init__`
- **EDFHeader** · `signal_reserved_offset`, `record_size`, `annotation_signals`, `complete_records`, `tail`, `validate_layout`, `annotation_ranges`
- **Module** · `_ascii_field`, `_int_field`, `two_digit_year`, `_clock`, `_date`, `parse_start`, `read_header`, `_read_header`, `validate_subject_id`, `_fit`, `edfplus_date`, `build_patient_field`, `_parse_edfplus_date`, `age_on`, `research_subfields`, `build_recording_field`, `check_year`, `_count_tal_texts`, `_annotation_spans`, `annotation_blocks`, `_annotation_pass`, `count_annotations`, `_verify_annotations`, `_stream_body`, `output_path_for`, `_checkpoint`, `_junction`, `find_edf_files`, `plan`, `new_header_block`, `new_signal_header`, `_annotation_patches`, `stamp_file_times`, `_stamp_or_warn`, `_verify_result`, `_overwrite`, `deidentify_file`, `scan`, `run_batch`
- **annotation_blocks** · `emit`
- **_Scrub** · `__init__`, `process`
- **_Patches** · `__init__`, `_check_size`, `append`, `finish`, `__iter__`, `restore`
- **_stream_body** · `transfer`
- **BatchResult** · `ok`, `failed`
- **ScanSummary** · `valid`

### [src/edf_deid/datepicker.py](../src/edf_deid/datepicker.py)

13 named definitions and 7 lambdas.

- **DatePicker** · `__init__`, `get`, `set`, `state`, `_open_key`, `open`, `_maybe_close`, `close`, `_step`, `_accept`, `_move`, `_render`, `_pick`

### [src/edf_deid/gui.py](../src/edf_deid/gui.py)

59 named definitions and 14 lambdas.

- **Module** · `_plural`, `_enable_hidpi`, `_set_icon`, `_open_in_explorer`, `_work_area`, `_place_window`, `main`
- **App** · `__init__`, `_on_destroy`, `_card`, `_build`, `_set_path_text`, `_path_edited`, `_clear`, `_review`, `_results`, `_browse_folder`, `_browse_files`, `_use_files`, `_enable_drop`, `_on_drop`, `_schedule_scan`, `_start_scan`, `_ensure_polling`, `_scan_message`, `_scan_done`, `_bad_tooltip`, `_show_bad`, `_no_plus`, `_no_annotations`, `_refresh`, `_output_dir`, `_open_annotations`, `open_editor`, `_busy_note`, `_show_editor`, `_open_folder`, `_note`, `_gather_options`, `_date`, `_check_date`, `_check_subject`, `_start`, `_cancel`, `_show_activity`, `_poll`, `_finish`, `on_close`, `_close_after_editor`
- **App._build** · `icon`
- **App._enable_drop** · `register`
- **App._on_drop** · `classify`, `finish_drop`
- **App._start_scan** · `work`
- **App.open_editor** · `work`, `wait`
- **App._show_editor** · `editor_closed`
- **App._start** · `work`
- **_place_window** · `fit`

### [src/edf_deid/review.py](../src/edf_deid/review.py)

7 named definitions and 1 lambda.

- **Module** · `size_label`, `results`
- **FileReview** · `__init__`, `_fill`, `_selection`, `_remove`, `destroy`

### [src/edf_deid/storage.py](../src/edf_deid/storage.py)

14 named definitions and 0 lambdas.

- **Module** · `check_regular`, `open_regular`, `named_stat`, `change_stamp`, `read_exact`, `write_exact`, `sync`, `_windows_lock`, `source`, `temporary_sibling`, `publish_copy`
- **open_regular** · `opener`
- **Revision** · `capture`, `check`

### [src/edf_deid/theme.py](../src/edf_deid/theme.py)

10 named definitions and 3 lambdas.

- **Theme** · `__init__`, `u`, `image`, `icon`, `_fonts`, `_install`, `_entry_menu`
- **Theme._fonts** · `mk`
- **Theme._install** · `button`
- **Theme._entry_menu** · `popup`

### [src/edf_deid/timing.py](../src/edf_deid/timing.py)

5 named definitions and 0 lambdas.

- **Module** · `valid_number`, `timekeeper`, `duration_of`
- **Timeline** · `__init__`, `add`

### [src/edf_deid/widgets.py](../src/edf_deid/widgets.py)

15 named definitions and 2 lambdas.

- **Tooltip** · `__init__`, `_schedule`, `_cancel`, `_show`, `_hide`
- **ResearchBanner** · `__init__`, `u`, `width_for`, `fit`, `_round_rect`, `_draw`
- **Spinner** · `__init__`, `start`, `stop`, `_tick`

### [packaging/check_frozen.py](../packaging/check_frozen.py)

1 named definition and 0 lambdas.

- **Module** · `check`

### [packaging/icon/make_icon.py](../packaging/icon/make_icon.py)

2 named definitions and 0 lambdas.

- **Module** · `encode_ico`, `main`

### [packaging/launch.py](../packaging/launch.py)

0 named definitions and 0 lambdas. Module-level code only.

### [packaging/theme/make_theme.py](../packaging/theme/make_theme.py)

6 named definitions and 0 lambdas.

- **Module** · `_rgba`, `icon`, `render`
- **icon** · `P`, `RR`
- **render** · `u`

### [packaging/version_info.py](../packaging/version_info.py)

0 named definitions and 0 lambdas. Module-level code only.

### [tools/benchmark.py](../tools/benchmark.py)

3 named definitions and 6 lambdas.

- **Module** · `run`
- **run** · `measure`, `batch`

### [legacy/edf_deidentifier_v1.py](../legacy/edf_deidentifier_v1.py)

0 named definitions and 0 lambdas. Module-level code only.
