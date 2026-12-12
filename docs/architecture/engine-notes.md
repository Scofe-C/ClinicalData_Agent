# Engine notes — yamaa

Facts about the pinned engine, each with evidence. Tags: `[Verified]` observed on the pinned
version, `[Docs]` from upstream docs only, `[Unknown]` open.
Pinned: yamaa 0.9.0 (language 1.0). Re-verify every section when the pin changes (ADR 0001).

## 0. P0 gate (2026-12-11): passed

| Gate item | Result | Evidence |
|---|---|---|
| yamaa installed on Windows and Linux; selftest passes | 5/5 on both | §3, ADR 0002 |
| Engine info identical on the parity fields | version 0.9.0, language 1.0, features match | §3, `tools/parity.py` |
| Python API confirmed | done | §1 |
| Missing values | answered | §4 P01 |
| Partial ISO 8601 dates | answered | §4 P02 |
| Sort stability and --SEQ | answered | §4 P03 |
| Numeric type and rounding | answered | §4 P04 |
| Join on one-to-many | answered | §4 P05 |
| CT case sensitivity | answered | §4 P06 |
| Custom functions and cross-language parity | Python verified; R at doc level; standalone CLI unknown | §4 P07 |
| ODM reading (added) | answered | §4 P08 |
| Same results on both platforms | 20 results, 0 differences; pytest passes on both | ADR 0002 |

Decisions that came out of the probes:
- ADR 0003: Parquet for intermediate artifacts.
- ADR 0004: agents may write custom functions, under audit.
- Trap catalog: S01 is ENGINE_LIMIT; C17 added.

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

## 4. Probes

Each answer is backed by `tests/engine_probes/test_pNN_*.py` (characterization tests).
- All eight probes pass on Windows and Linux.
- `tools.parity compare` finds 0 differences across 20 results.
- Assertions check `(condition, rule)` and exact values, never message text.

### P01 Missing values — `test_p01_missing_values.py` [Verified]
- **Inputs.**
  - A CSV empty field and a quoted `""` both arrive as **missing**. CSV cannot carry `""`, and `empty_string: present` on a CSV input fails with `empty_string_present_unsupported` (INPUT-9).
  - A Parquet `""` also becomes missing by default. With `empty_string: present` it is kept: length 0, `= ''` is true.
  - Blanks (`" "`) are kept. Nothing is trimmed.
- **Expressions.** A comparison with missing is UNKNOWN, so no `case` branch fires and the result is missing. Functions such as `str_length` return missing for a missing input.
- **Derived values.** A literal `''` stays a present empty string in memory, distinct from missing.
- **XPT.**
  - `submission()` refuses a present `""` with `transport_text_invalid` (XPT-7), because it would read back as missing.
  - **Gap:** a CSV artifact writes `""` as a quoted field, but reading it back yields missing. A submission built from a CSV artifact therefore never triggers XPT-7. In XPT, missing and `""` both read back as `""`.
- **Submission mechanics.**
  - `submission()` reads the *saved* artifacts. Without them it fails with `producer_contract_mismatch` (INPUT-11).
  - It needs `define:` set and that directory to exist; yamaa does not create it.
  - Content checks run before target checks.

### P02 Partial ISO 8601 dates — `test_p02_partial_dates.py` [Verified]
- **`precision`** reads up to the first unknown field: `2024-01` gives `month`, `2024` gives `year`, `2024---15` gives `year`. Invalid text goes to the `invalid:` handler.
- **`to_date`** turns a partial date into **missing** and never imputes. A datetime is cut to its date.
  - `to_date` has **no `invalid` handler**, so one non-ISO value fails the whole run (`invalid_date_text`, TIME-2).
- **`study_day`** follows trap C01:
  - The reference date is day 1 and the day before is −1. There is no day 0.
  - A partial date gives a missing study day.
- **`date_text`** returns ISO **text** at the collected precision. Writing that text to a `date` column fails (`conversion_failed`, VALUE-15).
  - `ddmonyyyy` accepts `15JAN2024` and `15Jan2024`.
  - It rejects `15-JAN-2024` (separators), `UN-JAN-2024` (unknown-day token) and `31FEB2024`.
- **Trap S07** can be handled inside yamaa by chaining `str_replace` (pattern `^UN|[- ]`) into `date_text` with forms `[ddmonyyyy, monyyyy]`. This gives `UN-JAN-2024` → `2024-01` and `UNK` → missing.

### P03 Sort stability and --SEQ — `test_p03_seq_ties.py` [Verified]
- `row_number` with `window.order_by` sorts **missing first**.
- Ties keep **input order** (a stable sort). Reordering the input swaps the --SEQ of tied records, and **no issue is raised**.
- Adding a unique tiebreaker to `order_by` makes --SEQ independent of input order.
- `output.order_by` is applied. Identical input gives identical output on both platforms.

### P04 Numeric type and rounding — `test_p04_numeric.py` [Verified]
- **Floats are plain IEEE binary64 and are never rounded implicitly.**
  - `68 * 2.54 == 172.72` (trap H02).
  - `0.1 + 0.2` stays `0.30000000000000004`.
- **`round_half_away_from_zero` rounds decimally:** 1.005 → 1.01 and −2.5 → −3. Python's `round(1.005, 2)` gives 1.0.
- **Int columns** accept `"68.0"` but refuse `"68.5"` (`field_parse_failed`, INPUT-7). Values are never truncated.
- **XPT:**
  - In-range binary64 values round-trip bit-exact, as checked by `repr`.
  - An out-of-range magnitude (1e-80) is refused (`xpt_value_out_of_range`, XPT-8).
  - A float column needs an explicit `length` (`submission_length_missing`, SUB-7).

### P05 Join on one-to-many — `test_p05_one_to_many.py` [Verified]
- A scalar read of an input with several matching records fails (`multiple_matches`, LOOKUP-10). The engine never picks one silently.
- `aggregate` and `intermediates` with `keep: first|last` keep exactly the base rows.
- `keep` on a tie takes the earlier input record, silently (the same issue as P03).
- **`COUNT` and `SUM` over zero matching records return missing, not 0.** `require_match` does not apply to aggregates or intermediates.

### P06 CT case sensitivity — `test_p06_ct_case.py` [Verified]
- `mapping` is **case-sensitive by default**.
- `case_sensitive: false` folds ASCII case but **does not trim**: `"mild "` stays unmapped. Keys that collide after folding fail with `ambiguous_dictionary`.
- **Trap H09** needs a trim (`str_replace`) followed by a case-insensitive mapping.
- **A bound codelist is enforced at run time and case-sensitively.** Lowercase `mild` fails `allowed_values_failed` (CT-7). The issue context lists the offending values and the subject keys.
- A codelist-bound spec run outside its project fails with `project_binding_missing` (CT-13).

### P07 Custom functions — `test_p07_custom_function.py`
- **[Verified] Python host:**
  - A function file names one callable per host language (`implementations: {python: module.attr}`).
  - The callable is resolved through the host process's `sys.path`, and its signature must match the declared `params`. For example, `math.fabs(x, /)` is refused (`invalid_callable`).
  - Launched non-isolated from the spec directory, a loose `.py` beside the spec is imported and executed. Under `python -I` it is not importable (`function_file_invalid`, FUNC-2, `invalid_callable`).
- **[Verified] Guards:**
  - Declared tests run first; a wrong implementation is refused (`function_conformance_failed`, FUNC-12).
  - Tests must cover the required obligations, such as `boundary`, or the file is refused (`missing_coverage_obligation`).
  - With `environments.python.lock`, a callable from an installed package that is not pinned in the lock is refused **before import** (`runtime_artifact_mismatch`, FUNC-3). No import-time code runs.
- **[Verified] The lock restricts packages, not callables.** With the lock declared and the host isolated, these still run:
  - a standard-library callable (`shlex.quote`), which has no distribution at all;
  - a callable from a pinned package (`yaml.safe_load`).

  Any signature-compatible callable in the standard library or in a pinned package can therefore be reached from a function file.
- **Cross-language:**
  - [Docs] R uses its own `implementations.r` entry, so a Python-only function cannot run under the R host. The R host was not tested.
  - [Unknown] Standalone CLI: not tested. Its `--host` and `--interpreter` options suggest it delegates functions to an installed Python or R interpreter.
  - Cross-language parity is verified for Python only.
- **Risk.** Custom functions are an arbitrary-code path. Lock plus `-I` narrows it but does not close it. Closing it needs function files to be human-written only: agents never author `type: function` files.
  - Runner conflict: `uv run python -m tools.engine` is a non-isolated launch with the repo root on `sys.path`, and `-I` would break `python -m tools.*`, because the project is not installed (`package = false`).
  - Both points are owner decisions.

### P08 ODM reading — `test_p08_odm.py` [Verified]
- `read_odm` returns a long table: one row per `ItemData`, with the subject, event, form, group and repeat keys, `ValuePresent`, `IsNull` and `SourceOrdinal`.
- **S02:** `IsNull="Yes"` becomes a row with no value. An absent item and a **misspelled ItemOID** both read as missing, **with no issue**. This holds even when `MetaDataVersion` declares the `ItemDef`s (`snapshot_meta.xml`); metadata only supplies `ItemName`/`FormName`.
- **S03:** repeat keys are preserved.
- **S06/H10:** an ItemOID used on two forms fails a bare `odm` read (`odm_not_unique`, NAME-13). It must be scoped, for example `form: [F.DM]`.
- **S01:** `TransactionType="Remove"` inside a snapshot, or `FileType="Transactional"`, makes yamaa **refuse the whole file** (`source_odm_transactional`, ODM-1). Item-level `Insert` and `Update` are accepted, but are not reported in the `TransactionType` column.

### P09 ODM → SDTM row shaping — `test_p09_odm_to_sdtm.py` [Verified]
- **`read_odm` output.** It keeps partialDate values as text and resolves `ItemName`, `FormName` and `EventName` from the metadata. It does **not** carry DataType, codelists or units, so the CRF must document those.
- **One row per subject:** `rows: [{group_by: [ODM.SubjectKey]}]`, with columns from `{odm: ODM.<ItemOID>}`.
- **One row per log line (AE):** group by (SubjectKey, ItemGroupOID, ItemGroupRepeatKey). The repeat key converts to an `int` column by type.
- **Horizontal VS to long:** write one row template per test with the same group keys and `filter: "... AND VSORRES IS NOT NULL"`. A test that was not collected yields no row.
- **One row per visit event, including repeating unscheduled events:** use `case` to fill the null repeat key of scheduled events.
- **Pitfalls, each asserted:**
  - A grouped template's `filter` cannot read raw record fields (`phase_boundary`, ROW-6). Derive the field into a column first, then filter on that column.
  - `TO_INT` is prohibited (FORMULA-13).
  - Key columns must not be missing (`missing_key`, OUTPUT-3).
  - `first_available` takes variables only, not literals.
