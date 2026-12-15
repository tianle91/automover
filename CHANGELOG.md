# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

The current version is the single line in [`VERSION`](VERSION). `python3 automover.py --version` prints it.

## [Unreleased]

### Added

- Metadata `match: person_name` matches keywords as substrings of selected field values, for person names embedded in unsegmented text. Optional `case_sensitive: false` case-folds field values and keywords before comparison, and optional `context_keywords` requires a guarded keyword's context keywords to appear in the same record.

- Opt-in folder matching using selected string fields in JSON metadata, with exact or whole-word keywords, Unicode NFC normalization, and match explanations. Supports JSON objects and lists of objects, validates folder/file rule combinations, and warns about invalid metadata.

- Interactive destination conflict prompts compare source and destination paths, entry types, file sizes, and UTC modification times before asking for a decision.

### Changed

- Folder rules with both name matchers and metadata now require both to match, consistently with file name/type filtering. Metadata-only folder rules continue to match on metadata alone.

- Keywords now match case-sensitive whole words or phrases. Spaces, punctuation, and underscores separate words, so `ive` no longer matches `live`. Use globs such as `*ive*` for substring matching or `IMG_*` for prefixes.

### Fixed

- Canonically equivalent NFC/NFD basenames and keywords/globs now match using Unicode NFC normalization. Original filenames, paths, and rule text are preserved for moves and reporting, and matching remains case-sensitive.

## [0.4.0] - 2026-10-24

### Added

- Named `move_target_templates` for reusing `files`, `folders`, `types`, and `extensions` via `move_targets: template_name`. Inline blocks remain supported.

- `--overwrite` and an interactive overwrite choice for destination conflicts. Existing destination folders are replaced in full.

### Changed

- Relative `target_path` values are now resolved from the directory containing the selected config file, independently of `--scan-path`.
- Relative `target_path` values may now resolve outside the scan path. Automover warns for these cross-directory destinations by default; use `--no-warn-external-targets` to suppress the warning.
- Renamed `--cwd` to `--scan-path`. The config is now loaded from the command's current directory while files are scanned and moved from the scan path.

## [0.3.0] - 2026-08-31

### Added

- `prompt` / `--prompt` lists top-level files and folders and prints a prompt an AI agent can use to generate `automover.yaml`. The CLI does not call a model.
- GitHub Actions CI running the stdlib unittest suite on Python 3.9 and 3.12.
- Optional `globs` list: case-sensitive `fnmatch` against the full basename (`IMG_*`, `*.jpg`).
- YAML subset loader accepts same-indent sequences (`keywords:` then `- item` at the same indent).

### Changed

- Python bytecode caches are gitignored.
- Extensions match `Path.suffix` (last suffix), not the stem and not a raw `endswith` on the whole name. Compound suffixes like `tar.gz` still match the trailing name.
- `video` no longer includes `.ts` (TypeScript collision). Use `.m2ts` / `.mts` or `extensions`.
- Documented that `documents` includes `.txt` / `.md` / `.csv`, and that the runtime is Python 3.9+.

### Fixed

- Removed duplicate `media` / `documents` / `archives` groups from `examples/automover.yaml`.

## [0.2.0] - 2026-08-31

### Added

- Optional `move_targets.types`: `image`, `audio`, `video`, `documents`.
- Optional `move_targets.extensions` (unioned with `types`, case-insensitive suffixes).
- Keywords are optional for file-only groups that set `types` or `extensions`. Folders still require keywords.

## [0.1.0] - 2026-08-31

### Added

- Initial CLI: read `automover.yaml` or `automover.yml`, match top-level basenames with case-sensitive keyword substrings, move into per-group `target_path` directories.
- Dry-run by default; `--apply` performs moves.
- Conflict handling: prompt to skip or rename; `--skip-conflicts` skips; never overwrites.
- Multi-group overlap: prompt to choose a group; `--first-group-wins` uses YAML order.
- `--validate`, `--config`, `--cwd`, `--verbose`.
- Stdlib-only YAML subset parser and unit tests.
