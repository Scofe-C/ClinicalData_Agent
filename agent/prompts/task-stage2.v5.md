# Task: {DATASET} (ADaM)

Round {round} of at most {max_rounds}. Work only in the current directory.

## Inputs (read only)
- `inputs/sdtm/`: the study's SDTM datasets (Parquet).
- `inputs/adam/adsl.parquet`, in a task other than ADSL: the study's subject-level analysis dataset (ADSL).
  Take subject-level variables (treatment, dates, populations) from it; do not derive them again.
- `inputs/design/adam_variables.md` (and `.parquet`): the variables to produce, with labels and types.
- `inputs/design/conventions.md`: the derivation conventions the sponsor has settled for this study. Follow them.
- `inputs/sap/extract.md`: extract of the statistical analysis plan and the sponsor's study rules. Follow it.
- `decisions/`: sponsor rulings (D-nnn). Follow them.
- `rules/`: normative rules, if any. Follow them.
- `schemas/`: file formats of yamaa specs, projects, functions and codelists, and of the review card.
  These files are large: look things up with `ctool schema` instead of reading them whole.
{knowledge}
## What to write
- `specs/{dataset}.yaml`: a yamaa spec for {DATASET}, output path `../output/{dataset}.parquet`, with every variable
  listed for {DATASET} in `inputs/design/adam_variables.md`, of the type given there.
- `specs/project.yaml` (required): a yamaa project whose `adam` section lists your specs, names the standard
  (`standards: [{{name: ADaMIG, version: "1.3", status: Final}}]`), publishes the define document at
  `define: ../output/define.xml` with `transport: dataset_json`, and lists any codelist files you write (`codelists:`).
  List every spec and function file in it. A custom function's Python implementation must be a module you write in
  the top directory (next to `specs/`).
- Define metadata in the spec, so the define document describes {DATASET}: the dataset's `submission` (label, class,
  structure, repeating) and, for every column, `submission` with `core` (Req, Cond or Perm), `mandatory` (true or
  false), `length` (and `significant_digits` for a float), a `codelist` for a column with a fixed set of values,
  `origins` (Predecessor naming the source column, Assigned, or Derived) and a `method` for a derived column.
  The engine enforces what you declare. Look the fields up with `ctool schema spec submission_column_class`.
- `cards/{dataset}/step.json`: the review card (format: `schemas/review-card.schema.json`, `stage` 2).
  Validate and render it: `ctool card render cards/{dataset}/step.json`.
  In card entries, `dataset` and `variable` name the analysis dataset and the variable you derive (for example `{dataset}`
  and a variable listed for {DATASET}). A question or issue that concerns particular subjects gets one entry per subject.
  A question about a rule that applies to every subject (for example how a variable is defined) gets one entry without a subject.

## Commands (the only ones Bash will run: one `ctool` command per call, no pipes, redirections or other programs)
- `ctool profile <file> [--sample N] [--top K] [--out FILE]`: a profile of a Parquet dataset.
- `ctool engine check <spec or project>` and `ctool engine run <spec or project> [--save]`.
- `ctool engine submission specs/project.yaml --section adam`: compose the define document (and its transport files).
- `ctool card validate <step.json>` and `ctool card render <step.json>`.
- `ctool schema [spec|project|function|codelists|card] [NAME] [--search WORD]`: the top-level fields of a file type,
  one definition (for example `ctool schema spec column_class`), or the definitions that mention a word.
Read, search and write files with the Read, Glob, Grep, Write and Edit tools.

## How to work
- Never change a value taken from SDTM to make a check pass. A value that looks like an entry error stays as it is and goes in the card's `data_issues`.
- A question the plan, rules and rulings do not settle goes in the card's `decisions_needed`, with the default you applied; continue with that default. With no sensible default, leave the value null and say so.
- Do not write expected values into specs or functions.
{feedback}
