# ADR 0008: Stage-1 evaluation framework (isolation, repair loop, eval, run record, metrics)

- Status: accepted (2026-12-12, P4a)
- Context: P3 produced the trap variants, the expected SDTM and the sealed test ledger. P4a turns "agent writes a spec, the engine runs it, checks decide" into a repeatable, auditable run. Stage 2 (SAP, ADaM, C10–C14) is P4b.

## Decision
1. **Isolation** (P4a U4).
   - Each run gets a fresh sandbox outside the repo (`runner.sandbox`; `RUNS_DIR`, default the system temp dir). `runner.sandbox` refuses a runs root below a `CLAUDE.md`.
   - The sandbox holds only:
     - the arm's inputs, copied from the variant MANIFEST with hash checks;
     - rulings and rules;
     - schemas;
     - workspace dirs.
   - It never holds the MANIFEST, the variant name, `datagen/` or anything judge-side.
   - The agent runs as headless Claude Code with `--restricted` and `--permission-prompts none`:
     - the file tools are confined to the sandbox;
     - no settings and no CLAUDE.md are loaded.
   - Bash runs only `ctool profile|engine|card|schema` (`tools/launch.py`). Verified live: chains, substitutions, redirections outside the box and env prefixes are all denied.
   - Four escape routes that use only allowed commands are closed and tested without an LLM:
     - the tools are read-only, live outside the box and are hash-checked;
     - `python -I` keeps the run dir off the front of `sys.path`;
     - spec paths and function implementations are confined (`tools.confine.check_spec`);
     - a Python audit hook refuses file access outside the run, subprocesses and sockets.
   - Every tool call is logged outside the box (`tool-log.jsonl`).
   - Transcripts are scrubbed: local paths and e-mail addresses removed.
   - Claude Code's persisted session directory for the box is deleted after the run.
   - Agent-visible excerpts are neutralized: no "used by" trap ids.
2. **Repair loop** (owner rulings P4a U5, U7).
   - **Unit.** A task is a domain plus its SUPP dataset. A task gets up to 3 rounds. Every task starts without the knowledge layer.
   - **Within a round:**
     1. an agent session;
     2. the runner runs the spec and CORE;
     3. the agent sees those checks and revises once (a resumed session under harness v2);
     4. the runner runs the spec and CORE again, and the round is scored.
   - **When the next round starts.** Only when the judge does not accept the round. The agent then learns only "not accepted", plus the engine and CORE output.
   - **R2** opens with a knowledge-lookup session. It then adds the knowledge layer: excerpts, lookup notes and `profile --ties`.
   - **R2 control** (`knowledge_control`): a seeded half of the tasks get a plain retry instead.
   - **R3** adds counterexamples `{dataset, key, var, out, expected}`: differing cells, missing records and unexpected records. R3 runs on dev and clean only.
   - **The test variant** is refused by the CLI. If it is ever run (P6), it stops after R2 and records counts only.
3. **Eval** (`eval.diff`, P4a U2, U5, U6).
   - **Pairing.** `eval.diff` pairs records by collected keys (`eval/record_keys.yaml`). It pairs tied keys by content; the fallback is `--SEQ`.
   - **Scope.**
     - It compares cells inside `zero_diff_scope.yaml`, only for the task's datasets.
     - Ledger instances outside the task are `not_attempted`.
     - A column the output lacks counts only where the expected data has values (owner ruling U6).
   - **Ledger scoring.** It scores cells by kind: `exact`, or `ask_default` plus a card entry.
   - **Card matching** uses the structured keys. The levels are exact, wrong section, partial (sent to the judge) and absent.
   - **Self-check.** `--selfcheck dev` attributes every clean-vs-variant difference to the ledger. Expected parquet keeps `_ROW` so ledger rows resolve.
4. **Run record** (`runner/record_schema.json`).
   - Every field CLAUDE.md requires is mandatory. A record without any one of them is invalid.
   - The record also includes:
     - the knowledge hash per round (`none` at R1);
     - the installed CORE version;
     - seeds read from repo sources, never from the ledger;
     - unchanged tools;
     - the function and spec audit (callables, function tests, data sources, engine-made intermediates);
     - the tool log;
     - per-session trajectories (counts) and how each session ended.
   - Token accounting:
     - `modelUsage` is cumulative per session, including resumed sessions, so the runner sums only the increase per session id;
     - `--max-budget-usd` applies per invocation (verified).
   - Data-bearing artifacts stay under the runs root: outputs, cards, scrubbed transcripts, cell diffs and `trajectory.md`.
   - `experiments/<run_id>/` gets only the config and the values-free record. It is gitignored. Run configs in `experiments/*.yaml` are committed.
5. **Harness v2** is the default for experiments (P4a U6). It has three parts:
   - task message v2: the Bash rules and schema lookup;
   - `ctool schema` instead of reading 178 KB schemas;
   - the in-round revision resumes the first session.

   Evidence (clean DM, R1, n=1):
   - opus v1 → v2: not accepted (session 1 hit its budget) → accepted.
   - sonnet: $1.91 → $1.09, and 6 → 1 missing value-bearing columns.
   - In both models, schema text read fell by about 95%, and Bash denials fell to 0.
6. **Pre-registered metrics** (`agent/metrics/v1.yaml`, owner rulings U7).
   - The P4a experiment is an exploratory pilot. It reports estimates and seeded bootstrap intervals and makes no confirmatory tests.
   - The design: sonnet is the primary model and opus the reference on a subset. The R2 control is seeded.
   - The metrics:
     - M1 cell accuracy;
     - M2 trap pass;
     - M3 and M4 ASK and FLAG card logging;
     - M5 acceptance.
   - The file's sha256 is in `docs/experiment/test-ledger.lock`. The re-lock left the test ledger and ODM hashes unchanged.

## Consequences
- **P5 (human smoke) uses the same runner and eval** on the clean variant. A spec must reach zero difference.
- **P6 runs the pilot allocation in `agent/metrics/v1.yaml`.** After that, a change to the metrics, the harness default or the loop rules needs an owner-approved re-lock or a new metrics version.
- **Residual risks.**
  - The audit hook does not see native code reached from function implementations (for example ctypes). Only path confinement and audit flags cover it.
  - The Bash allowlist relies on Claude Code's command parser. This was verified for 2.1.346. Re-verify the probes on CLI upgrades.
  - The harness evidence is n=1 per model.
- **Next harness candidate (v3, not done).** Trajectories show that engine trial-and-error dominates the first session: opus made 37 engine calls with 27 errors. Candidates are a minimal generic spec example or clearer engine errors.

## P4a gate (2026-12-12): passed
| Gate item | Result | Evidence |
|---|---|---|
| Scripted agent end to end on dev with expected scores | dm and ae, R1–R3, valid record, R2 split knowledge/retry as seeded, 20 counterexamples at R3, M1 computed on real counts | `runner.loop` with `ScriptedAgent` (host only, counts) |
| Negative isolation tests | 4 escape routes plus guard, refusals, tool log, test variant sealed | `tests/test_sandbox.py`, `tests/test_runner.py` |
| Live agent runs record completely | 5 runs (haiku, sonnet ×2, opus ×2); the haiku record was invalid from a since-fixed bug (CORE version) | `experiments/<run_id>/record.json` (local) |
| pytest | Windows 338 passed, 1 skipped (CORE env not loaded); Linux 337 passed, 2 skipped | `uv run pytest`; Docker image |
| Windows/Linux parity | 24 results, 0 differences | `tools.parity compare` |
| Path scan | 0 findings | `tools.check_no_local_paths` |
| Test ledger lock | match | `datagen.inject_traps --check` |
