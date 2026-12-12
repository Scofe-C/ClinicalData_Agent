# Engine notes — yamaa

Facts about the pinned engine, each with evidence. Tags: `[Verified]` observed on the pinned
version, `[Docs]` from upstream docs only, `[Unknown]` open.
Pinned: yamaa 0.9.0 (language 1.0). Re-verify every section when the pin changes.

## 1. Python API (0.9.0) — [Verified] `dir(yamaa)`, `inspect.signature`, `python -m yamaa --help`

| Purpose | Call | Returns |
|---|---|---|
| Engine info | `yamaa.info()` | dict: `version`, `language_versions`, `features`, `host`, `host_version`, `platform` |
| Self-test | `yamaa.selftest()` | `SelfTest`: `.status`, `.cases` (Table: case, status, message), `.info` |
| Load spec | `yamaa.spec(path)` | `Spec` (lazy; nothing read until a method runs) |
| Static check | `Spec.check(parent=None, *, progress=None, threads=None)` | `Check`: `.status`, `.issues`, `.timings` |
| Run | `Spec.run(*, stream=False, progress=None, inputs=None, threads=None)` | `Run`: `.status`, `.output`, `.issues`, `.report`, `.timings` |
| Write outputs | `Run.save()` | list of paths written (report first, then dataset) |
| Project | `yamaa.project(path)` | `Project`: `.check()`, `.run(section)`, `.spec(name)`, `.names`, `.submission` |
| ODM | `yamaa.read_odm(source, *, archive_member=None, ...)` | Table, one row per clinical item |
| Other | `lint(paths, fix=False)`, `schema(type)`, `conditions()`, `cli(args)` | |

- `Table` exposes `to_pylist()`, `to_polars()`, `to_pandas()`, `to_arrow()`, `column_names`, `num_rows`.
- Issue rows: `severity, phase, condition, rule, spec_paths, file, line, column, message, context, source_span, operand_route`.
- Errors: `yamaa.Error` (`.issues`, `.paths`), subclass `yamaa.StateError`; `yamaa.InterfaceError` on a native/Python mismatch.
- CLI: `python -m yamaa [--format text|json] {check|run|submission|resolve|read-odm|lint|schema|conditions|selftest}`. Exit 0 succeeded, 1 findings, 2 could not run.
- The R function `yamaa_info()` is the R name; Python uses `yamaa.info()`.

## 2. Behaviour notes found while building the wrapper — [Verified]

- **`check()` reads no data.** A spec that references a field missing from its input (`DM.NOPE`) passes `check()` and fails only at `run()` with `unknown_field` (NAME-3). Evidence: `tests/test_engine_tool.py::test_run_bad_spec_reports_unknown_field`, fixture `tests/fixtures/engine_tool/bad.yaml`.
  Consequence: the repair loop must use `run()` feedback, not only `check()`.
- **Issue paths echo the path form given.** An absolute spec path yields absolute `file` values in issues, and `save()` returns absolute paths. `tools.engine` passes cwd-relative paths and scrubs every output string (`tools/engine.py::scrub`).
- **A failed run refuses `save()`** with `yamaa.Error`, which includes the first issue in its message.

## 3. Engine identity across platforms

`info()` carries `host`, `host_version` and `platform`, which differ between Windows and Linux by design.
- **Must match** (`tools.engine.PARITY_KEYS`): `version`, `language_versions`, `features`.
- **Recorded only** (`RECORD_ONLY_KEYS`): `host`, `host_version`, `platform`.
- Selftest and info alone do not prove the two platforms behave the same, so `tools/parity.py` also compares, for every probe spec, the status, the issue signature and the output hash. Setup is in ADR 0002.

[Verified] 2026-12-11, Windows vs Linux (Docker):
- Both platforms report version 0.9.0, language 1.0 and features `odm, parquet, readstat, yaml`.
- Selftest passed 5/5 on both.
- `tools.parity compare` found 0 differences.
- Python patch levels differ (3.12.13 vs 3.12.16). This field is recorded only.

## 4. Probes (U4)

_To be filled: missing values · partial ISO 8601 dates · sort stability and --SEQ · numeric type and rounding · one-to-many join · CT case sensitivity · custom functions · ODM reading._
