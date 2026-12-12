# ADR 0001: Python 3.12 and exact engine pins

- Status: accepted (2026-12-11)
- Context: CLAUDE.md asked P0 to confirm Python 3.12 against yamaa wheel support, and to pin the engine.

## Decision
- **Python 3.12** (`requires-python = ">=3.12,<3.13"`, `.python-version` = 3.12).
  - `cdisc-rules-engine` 1.0.0 requires `>=3.12,<3.13`.
  - yamaa 0.9.0 ships `cp312-abi3` wheels for win_amd64, manylinux_2_28 x86_64 and aarch64, and macOS arm64.
- **Exact pins:**
  - `yamaa==0.9.0`. It is pre-1.0, and its docs already describe a 1.0 contract.
  - `cdisc-rules-engine==1.0.0`.
  - Other dependencies use lower bounds, resolved in the committed `uv.lock` (77 packages, no conflicts; pandas 3.1.2 as CORE requires).
- **Direct dependencies** are declared even when they would also arrive transitively. Example: `pyarrow` is used by `tools/parity.py`.

## Upgrade procedure (yamaa or CORE)
Do not upgrade without a new ADR. For each bump:
1. Change the pin, then run `uv lock` and `uv sync`.
2. Run `uv run pytest` on Windows, and inside the parity image (ADR 0002).
   - `tests/engine_probes/` are characterization tests, so any changed behaviour fails here.
3. Run `tools.parity collect` on both platforms, then `compare`. Expect 0 differences.
4. Update `docs/architecture/engine-notes.md`: every changed probe, and the API table if it changed.

## Consequences
- Moving to Python 3.13 waits on CORE.
- The CORE wheel does not ship a rules cache. P4 must supply one from the CORE repository, without an API key, as CLAUDE.md requires.
