# ADR 0003: Parquet for every intermediate artifact

- Status: accepted (owner ruling, 2026-12-11)
- Context: engine-notes P01.
  - `submission()` builds XPT from the *saved* artifacts.
  - yamaa refuses to write a present empty string to XPT (`transport_text_invalid`, XPT-7). It would read back as missing.
  - A CSV artifact writes `""` as a quoted field. Read back, it becomes missing. So the guard never fires.
  - CSV inputs cannot carry `""` at all (INPUT-9).

## Decision
Write every spec output that another spec or a submission reads as **Parquet** (`output.path: *.parquet`).
- Use CSV only for human-facing exports. Nothing downstream reads them.
- Inputs that must keep `""` distinct from missing use Parquet with `empty_string: present`.

## Consequences
- The engine's empty-string and transport guards stay effective end to end.
- `*.parquet` is gitignored. Test fixtures that need Parquet make it at test time.
- Agent-written specs: the runner (P4) checks that every `output.path` read downstream ends in `.parquet`. It reports a CSV intermediate as a spec defect.
