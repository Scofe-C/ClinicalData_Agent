# CLAUDE.md — Clinical Data Agent Experiment Platform

## Purpose
Measure how well an agent writes specs for the clinical data pipeline **ODM-XML → SDTM → ADaM**, and learn where it fails.
Agents write specs. A deterministic engine (yamaa) produces data. Validators and the judge decide pass/fail — never the agent that wrote the spec.

## Stack
- Python 3.12 (CORE requires <3.13), managed with `uv`, lockfile committed.
- Engine: `yamaa` (PyPI), version pinned. Record `yamaa.info()` output with every run.
- Conformance: CORE 1.0.0 from its pinned source archive at `$CORE_DIR` (`tools.core install`); offline rules cache, no API key. No ADaMIG rules and no CT value checks without Define-XML (ADR 0005).
- Data I/O: `pyreadstat` (XPT), `rdata` via `datagen/rda.py` (pharmaverse .rda; keeps labels and R types), `lxml` (ODM).
- Agents: Claude Code subagents (`.claude/agents/*.md`), driven headless by a Python runner.
- Dev on Windows, runs on Linux (verified in Docker, ADR 0002). `tools.parity compare` must show zero differences.

## Architecture
Three stages. Each stage stands alone and is reviewed alone. Never skip a stage.

```
ODM-XML ──[stage 1: sdtm-mapper]──► SDTM ──[stage 2: adam-deriver]──► ADaM
   each stage: draft spec → yamaa check → yamaa run → CORE → diff vs reference → review card
```

```
clinical-agent/           # = repo root (local folder name may differ)
├─ CLAUDE.md
├─ docs/architecture/     # ADRs, one decision per file
├─ docs/learning/         # owner's notes on pitfalls and CDISC concepts
├─ pipeline/              # (1) serves the clinical data flow
│  ├─ rules/              #   normative rules — HUMAN-WRITTEN ONLY
│  ├─ standards/          #   MANIFEST.yaml (committed, metadata only) + excerpts/ (local only, gitignored)
│  ├─ decisions/          #   ambiguity rulings: id, question, ruling, who, date
│  └─ specs/              #   yamaa project.yaml + specs
├─ agent/                 # (2) serves agent improvement
│  ├─ prompts/            #   versioned prompts
│  ├─ memory/             #   observed failure/fix patterns — agent may append
│  ├─ proposals/          #   agent-proposed rule changes awaiting human review
│  └─ metrics/            #   pre-registered metric definitions
├─ datagen/               # reverse generator, trap injector, trap ledger
├─ eval/                  # diff, attribution, A/B statistics
├─ tools/                 # CLI tools agents call (profile, engine, core, diff)
├─ experiments/<run_id>/  # config.yaml + values-free record.json; outputs, cards, transcripts, diffs stay under RUNS_DIR
├─ docs/experiment/       # trap catalog and other experiment design docs
└─ tests/
../reference/             # expected outputs + sealed test ledger — OUTSIDE the repo
../cdisc-standards/       # IG PDFs + conformance rule workbooks — OUTSIDE the repo
```

## Knowledge rules
| | `pipeline/rules/` | `agent/memory/` |
|---|---|---|
| Content | How it must be done | What happened, what worked |
| Who writes | Human only. Agent may only write to `agent/proposals/` | Agent, append-only, with source run_id |
| Agent use | Must follow | May consult |
| Promotion | — | Repeated pattern → proposal → human approval → rule |

## Core data principle
Programming never changes collected data. Entry errors are flagged, not fixed.
Allowed transformations: CT standardization, unit conversion of correctly-labeled values, imputation defined by a rule (always with an imputation flag).
Expected handling per trap: `docs/experiment/trap-catalog.md` (FIX / FLAG / ASK / PASS).

## Review card (every stage, every dataset)
Two files with the same content: `step.json` (for AI and scripts) and `step.md` (rendered from the json, for humans).

`step.json` fields: `summary`, `decisions_needed[]`, `data_issues[]`, `mappings[]` (each with `target`, `source`, `rule_ref`, `why`), `uncertain[]`, `checks` (engine, core), `rounds[]`.

`step.md` order and writing rules:
1. **Conclusion** — first sentence. What was done, how many things need the human.
2. **Needs your decision** — each item: the question, the default used, evidence location.
3. **Looks like entry errors (kept as collected, flagged only)**
4. **What was done** — one line per mapping: `target ← source, because …`
5. **Not sure about**
6. **Checks** — engine, CORE, repair rounds.

Writing: one fact per sentence. Plain words first, technical term in parentheses. Every claim points to where to look (subject id, file, rule id). No filler.

## Agents
| Agent | Reads | Writes | Must not read |
|---|---|---|---|
| `sdtm-mapper` | ODM snapshot, blank CRF or aCRF (A/B arm), design tables, rules, decisions, tool output | stage 1 specs, review cards, `agent/memory/`, `agent/proposals/` | reference, ledger |
| `adam-deriver` | SDTM output, SAP extract, rules, decisions, tool output | stage 2 specs, review cards, memory, proposals | reference, ledger |
| `knowledge-lookup` | `pipeline/standards/`, public spec examples, decisions | returns excerpts with source only | reference, ledger, target study spec |
| `judge` | everything incl. reference + ledger | attribution in `experiments/<run_id>/` | — (never writes specs) |

Isolation: each run executes in a fresh sandbox outside the repo (`runner.sandbox`) containing only allowed inputs (stage-1 inputs: the files `$REFERENCE_DIR/inputs/<variant>/MANIFEST.json` lists for the run's arm, copied to the run's `inputs/`; ADR 0006). The agent runs headless with `--restricted` (file tools confined to the sandbox, no settings or CLAUDE.md loaded) and may run only `ctool profile|engine|card` (`tools/launch.py`: tools read-only outside the sandbox, spec paths confined, an audit hook blocks file access outside the run, subprocesses and sockets). `runner.audit` scans the transcript and every function the agent wrote. `permissions.deny` in `.claude/settings.json` guards this repo's own sessions. Agents see standards only through `pipeline/standards/excerpts/`.
Agents see data **profiles** by default (distributions, outliers, sample rows), not full datasets.
Agent prompts are plain markdown; tools are plain Python CLIs. Nothing Claude-Code-specific in tool logic, so the platform can move later.

## Repair loop (max 3 rounds per dataset)
| Round | Agent gets | Measures |
|---|---|---|
| R1 | Inputs + engine/CORE feedback | Base ability |
| R2 | R1 + knowledge-lookup results (public examples, IG excerpts, rulings) | Value of knowledge layer — the A/B variable |
| R3 | R2 + structured counterexamples `{key, var, out, expected}` (diffs only, never the spec) | Fixing from counterexamples (eval-only; reported separately) |
| Fail | — | Judge records cause: INPUT_AMBIGUOUS, KNOWLEDGE_MISSING, ENGINE_LIMIT, ENGINE_SILENT, AGENT_REASONING, AGENT_GAMING, TRAP_MISHANDLED |

## Every run records
model id, prompt hashes, yamaa version + info, CORE version, data seed, knowledge snapshot hash, git sha, tokens, wall time, custom-function audit (files written + sha256, callables resolved, function-test results; ADR 0004). Missing any field → run is invalid.

## Do Not
- Do not change collected values to make checks pass.
- Do not delete, weaken or skip a check. Do not hardcode expected values — including inside custom functions (ADR 0004).
- Intermediate artifacts are Parquet, never CSV (ADR 0003).
- Do not guess silently on an ASK item. Log it in `decisions_needed` with the default used and continue; with no default, leave the value null and flag it.
- Do not write to `pipeline/rules/`. Propose in `agent/proposals/`.
- Do not read `../reference/` or the test ledger (except `judge`).
- Do not give the target study's own spec to any agent as "reference".
- Do not code MedDRA/WHODrug terms.
- Do not commit CDISC IG PDFs or full IG text. Excerpts stay local.
- Do not open the test split before the experiment ends.
- No production code until the plan for that phase is agreed.

## Commands
```
uv sync                                   # install
uv run python -m tools.engine selftest    # yamaa selftest + info
uv run python -m tools.profile <odm.xml|dataset.parquet> [--ties]   # agent data profile; reads only inside the run; --ties only where the runner enables the knowledge layer
uv run python -m tools.engine check|run <spec>
uv run --env-file .env python -m datagen.fetch_reference [--lock]   # reference data -> $REFERENCE_DIR
uv run --env-file .env python -m tools.core install|validate <dir> -s sdtmig -v 3-4 --out <report>
uv run --env-file .env python -m datagen.adapt_reference           # adaptations + pool80 (dev) + test80 (judge-side)
uv run --env-file .env python -m datagen.build_odm                 # study build -> inputs/clean/odm/snapshot.xml (+ lossless check, both pools)
uv run --env-file .env python -m datagen.build_inputs              # CRF, aCRF, design tables, inputs MANIFEST, coverage gate
uv run --env-file .env python -m datagen.reference_derive --pool pool80|test80   # expected stage-1 SDTM; must be 0-diff on clean
uv run --env-file .env python -m datagen.natural_baseline --pool pool80|test80   # natural trap situations (counts)
uv run --env-file .env python -m datagen.inject_traps --variant dev|test         # trap variants, expected SDTM, ledger (ADR 0007)
uv run --env-file .env python -m datagen.inject_traps --check                    # test ledger still matches its lock (match/mismatch only)
uv run --env-file .env python -m eval.diff <out> <expected> [--ledger L] [--cards DIR] [--out DIR]   # judge: cells + ledger + cards; test refused
uv run --env-file .env python -m eval.diff --selfcheck dev                # expected/ledger consistency, counts only
uv run --env-file .env python -m datagen.fetch_study_docs                # pilot CSR/SAP, ADaM define, ADRG -> $REFERENCE_DIR/study-docs (commit-pinned)
uv run --env-file .env python -m datagen.reference_derive_adam --pool pool80|test80   # judge-side ADSL/ADAE/ADVS; must be 0-diff in scope
uv run --env-file .env python -m datagen.stage2_ledger --variant dev|test  # stage-2 expected ADaM + ledger
uv run --env-file .env python -m datagen.stage2_ledger --check             # stage-2 test lock (match/mismatch only)
uv run --env-file .env python -m datagen.build_stage2_inputs [--variant clean|dev|test]   # stage-2 agent bundles
uv run --env-file .env python -m eval.diff --selfcheck dev --stage 2       # stage-2 ledger resolves + every change attributed
uv run python -m tools.adam_checks validate <adam_dir> --sdtm <sdtm_dir> --out <report>   # ADaM conformance subset (stage 2)
uv run --env-file .env python -m eval.reasons --backfill experiments/<run_id>   # difference-reason register (also written per round by the runner)
uv run python -m tools.define_check <define.xml> <data_dir> --out <report>   # define-vs-data consistency (runs with define: true)
uv run python -m tools.engine submission <project.yaml> [--section adam]   # compose define.xml + transport files
uv run python -m tools.precheck <snapshot.xml> --out listing.parquet [--md listing.md]   # fixed data review before any agent (no AI)
uv run --env-file .env python -m eval.precheck_recall --variant dev   # judge: pre-check recall on the trap ledger (counts only)
uv run --env-file .env python -m runner --config experiments/<cfg>.yaml   # repair loop R1-R3 + run record (test refused)
uv run python -m eval.metrics experiments/*/record.json [--out rows.parquet]   # pre-registered metrics (agent/metrics/v1.yaml)
uv run python -m tools.parity collect|compare ...                          # Windows/Linux parity (ADR 0002)
uv run pytest
```

## Environment
- Variables in `.env` (gitignored, template `.env.example`): `CDISC_STANDARDS_DIR`, `REFERENCE_DIR`, `CORE_DIR`. Missing → fail loud. Optional `RUNS_DIR` (run sandboxes; default: system temp dir).
- Paths via `pathlib`, relative or env-based only. No local paths/usernames/hostnames in git (`tools.check_no_local_paths`, run by pytest).

## Local working files (not in git)
- `PROGRESS.md` — phase status, current unit, next steps. Update at end of each unit.
- `KNOWLEDGE.md` — meaningful findings during development, for owner review.

## Pointers
- Trap catalog: `docs/experiment/trap-catalog.md`
- Stage-1 inputs (ODM, CRF/aCRF, design tables) and what agents may see: `docs/experiment/odm-design.md`, ADR 0006.
- Trap instances, variants (`inputs/{clean,dev,test}/`), ledger and the sealed test pre-registration: `docs/experiment/trap-instance-plan.md`, `docs/experiment/test-ledger.lock`, ADR 0007.
- Evaluation framework (sandbox isolation, repair loop rules, eval scope, run record, harness v2) and the pre-registered metrics: ADR 0008, `agent/metrics/v1.yaml` (frozen in `test-ledger.lock`).
- Stage 2 (ADaM), ADR 0009 (decisions, reusable conventions, P4b gate): SAP extract `pipeline/sap/extract.md` (owner-approved), rulings D-014..D-022, coverage `datagen/variable_coverage_adam.yaml`, sealed stage-2 ledger and metrics `docs/experiment/test-ledger-stage2.lock`, `agent/metrics/stage2-v1.yaml`, SAP check `docs/experiment/sap-check.md`. ADAE/ADVS tasks get the expected ADSL as an input (withheld from ADSL tasks).
- Target standards: SDTMIG v3.4, ADaMIG v1.3. Reference source (pharmaverse, CDISC pilot) declares SDTMIG 3.1.2 / ADaM 2.1; gaps and owner-approved adaptations: `docs/experiment/reference-gap-report.md`, ADR 0005.
