# ADR 0003: Parquet for every intermediate artifact

- Status: accepted (owner ruling, 2026-12-11)
- Context: engine-notes P01.
  - `submission()` builds XPT from the *saved* artifacts.
  - yamaa refuses to write a present empty string to XPT (`transport_text_invalid`, XPT-7). It would read back as missing.
  - A CSV artifact writes `""` as a quoted field, but reading it back yields missing. The guard therefore never fires.
  - CSV inputs cannot carry `""` at all (INPUT-9).

## Decision
Every spec output that another spec or a submission reads is written as **Parquet** (`output.path: *.parquet`).
- CSV is allowed only for human-facing exports, which nothing downstream reads.
- Inputs that must keep `""` distinct from missing use Parquet with `empty_string: present`.

## Consequences
- The engine's empty-string and transport guards stay effective end to end.
- `*.parquet` is gitignored, so test fixtures that need Parquet generate it at test time.
- Checking agent-written specs: the runner (P4) verifies that every `output.path` read downstream ends in `.parquet`. A CSV intermediate is reported as a spec defect.
