# ClinicalData_Agent

This platform measures how well an AI agent writes specs for clinical trial data. It also finds where the agent fails, and why.

## Pipeline

```mermaid
flowchart LR
    ODM[ODM-XML<br/>collected data] -->|stage 1<br/>sdtm-mapper| SDTM[SDTM]
    SDTM -->|stage 2<br/>adam-deriver| ADaM[ADaM]
```

Each stage runs the same loop for each dataset:

```mermaid
flowchart LR
    A[Agent writes spec] --> B[Engine check]
    B --> C[Engine run<br/>yamaa]
    C --> D[Conformance<br/>CDISC CORE]
    D --> E[Diff vs expected data]
    E --> F[Review card<br/>for the human]
    D -. feedback, max 3 rounds .-> A
```

The agent writes the spec only. A fixed engine makes the data. Validators and a judge decide pass or fail.

## Key points

| Point | Why it is important |
|---|---|
| **The agent does not grade itself.** | A deterministic engine makes the data. Validators and a judge give the result. |
| **Sealed test set.** | The test ledger stays outside the repo. Its hash is locked before the experiment. Nobody tunes the agent on the test data. |
| **Planted traps.** | Input data contains known traps (entry errors, ambiguities). Each trap has a pre-registered correct action: FIX, FLAG, ASK or PASS. This measures judgment, not only mapping. |
| **Collected data stays as collected.** | The agent must flag entry errors. It must not "fix" them to make checks pass. |
| **Strict isolation.** | Each run uses a new sandbox. An audit hook blocks file access outside the run. A transcript audit finds attempts to cheat. |
| **Failure causes, not only scores.** | The judge gives each failure one cause: input ambiguous, knowledge missing, engine limit, engine silent, agent reasoning, agent gaming, or trap mishandled. |
| **Repair rounds isolate one variable.** | R1 measures base ability. R2 adds a knowledge layer (the A/B variable). R3 adds counterexamples and is reported separately. |
| **Reproducible.** | Each run records model, prompt hashes, engine and CORE versions, data seed, git commit, tokens and time. Windows and Linux give the same output. |
| **Human review in plain words.** | Each dataset gets a review card: conclusion first, then the decisions the human must make. |

## Rules

- Programs do not change collected data. They flag entry errors only.
- The agent cannot read the expected data or the test ledger.
- Each dataset gets a maximum of 3 repair rounds.
- A run without all record fields is not valid.

## Requirements

- Python 3.12 and `uv`
- CDISC standards, reference data and CORE, outside this repo. Set their paths in `.env`.

## Start

```
uv sync
cp .env.example .env
uv run python -m tools.engine selftest
uv run pytest
```

## Run an experiment

```
uv run --env-file .env python -m runner --config experiments/<cfg>.yaml
uv run python -m eval.metrics experiments/*/record.json
```

## Folders

| Folder | Contents |
|---|---|
| `pipeline/` | Rules, decisions, specs |
| `agent/` | Prompts, memory, proposals, metrics |
| `datagen/` | Input data and trap generator |
| `runner/` | Sandbox, repair loop, run record |
| `eval/` | Diff, metrics, statistics |
| `tools/` | CLI tools for the agent |
| `docs/` | Design decisions (ADR) and experiment design |

`CLAUDE.md` has the full plan and all commands.
