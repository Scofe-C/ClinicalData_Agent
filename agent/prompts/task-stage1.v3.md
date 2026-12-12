# Task: {DATASET} (SDTM)

Round {round} of at most {max_rounds}. Work only in the current directory.

## Inputs (read only)
- `inputs/odm/snapshot.xml`: the EDC export (ODM 1.3.2 snapshot).
- `inputs/crf/`: the case report form.
- `inputs/design/`: study design tables (Parquet; preview in `inputs/design/README.md`).
{precheck}- `decisions/`: sponsor rulings (D-nnn). Follow them.
- `rules/`: normative rules, if any. Follow them.
- `schemas/`: file formats of yamaa specs, projects, functions and codelists, and of the review card.
  These files are large: look things up with `ctool schema` instead of reading them whole.
{knowledge}
## What to write
- `specs/{dataset}.yaml`: a yamaa spec for {DATASET}, output path `../output/{dataset}.parquet`.
  If {DATASET} needs supplemental qualifiers, also `specs/supp{dataset}.yaml` with output `../output/supp{dataset}.parquet`.
- `specs/project.yaml`, if you write custom functions or more than one spec: list every spec and function file in it.
  A custom function's Python implementation must be a module you write in the top directory (next to `specs/`).
- `cards/{dataset}/step.json`: the review card (format: `schemas/review-card.schema.json`).
  Validate and render it: `ctool card render cards/{dataset}/step.json`.

## Commands (the only ones Bash will run: one `ctool` command per call, no pipes, redirections or other programs)
- `ctool profile <file> [--sample N] [--top K] [--out FILE]`: a profile of the ODM or of a Parquet dataset.
- `ctool engine check <spec or project>` and `ctool engine run <spec or project> [--save]`.
- `ctool card validate <step.json>` and `ctool card render <step.json>`.
- `ctool schema [spec|project|function|codelists|card] [NAME] [--search WORD]`: the top-level fields of a file type,
  one definition (for example `ctool schema spec column_class`), or the definitions that mention a word.
Read, search and write files with the Read, Glob, Grep, Write and Edit tools.

## How to work
- Never change a collected value to make a check pass. A value that looks like an entry error stays as collected and goes in the card's `data_issues`.
- A question the rules and rulings do not settle goes in the card's `decisions_needed`, with the default you applied; continue with that default. With no sensible default, leave the value null and say so.
- Do not write expected values into specs or functions.
{feedback}
