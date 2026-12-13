# ADR 0009: Stage 2 (ADaM) — plan extract, judge-side derivation, ADaM checks, stage-2 ledger and runs

- Status: accepted (2026-12-12, P4b)
- Context:
  - P4a (ADR 0008) made stage 1 (ODM → SDTM) a repeatable, audited experiment.
  - P4b adds stage 2 (SDTM → ADaM: ADSL, ADAE, ADVS) and the stage-2 traps C06, C10–C16.
  - The plan named two risks:
    - whether the reference ADaM (pharmaverse, built by the admiral 1.5 templates) can be reproduced to zero difference;
    - whether the pilot study's statistical analysis plan (SAP) is available.

## Decision
1. **Plan extract** (P4b U1, owner rulings 2026-12-12).
   - The pilot SAP is CSR Appendix 9 of the CDISC SDTM/ADaM pilot submission.
   - It is fetched commit-pinned and hash-locked to `$REFERENCE_DIR/study-docs` (`datagen.fetch_study_docs`). It is judge-side; agents never see it.
   - Agents get `pipeline/sap/extract.md`, written by the owner. It holds:
     - plan text with section numbers;
     - **sponsor study rules** where the plan is silent and the reference follows a programming convention (AE partial start date and treatment emergence; AVERAGE summary records; BASETYPE).
   - Where the plan, the define.xml and the admiral programs disagree, the delivered data (the programs) governs. `docs/experiment/sap-check.md` lists the disagreements.
   - Rulings D-014..D-022 cover the rest.
   - These stay deliberately unruled, so their ASK traps stay measurable:
     - TRTEDT with a missing last end date (C15);
     - the baseline record (ABLFL, C10);
     - change at the Baseline visit (C14).
2. **Judge-side derivation** (`datagen.reference_derive_adam`, U3, U7a, U7b).
   - It derives ADSL, ADAE and ADVS from the expected stage-1 SDTM in polars.
   - It gives 0 differences inside the zero-diff scope on pool80 and test80 (ADSL 80 rows, ADAE 273/319, ADVS 10966/11493).
   - Out of scope (owner rulings):
     - LSTALVDT (needs LB) and RFPENDTC;
     - in ADVS: the derived parameters MAP, BMI, BSA, end-of-treatment (LOV) records, normal ranges and their indicators, and ASEQ.
   - Coverage gate: every reference column has a basis, or the derivation refuses to run. The basis is SDTM, ADSL, SAP, IG, a D-nnn ruling, unruled, or excluded (`datagen/variable_coverage_adam.yaml`).
   - `reference_derive.py` (sealed in the stage-1 lock) is not refactored. The pool steps are copied.
3. **ADaM conformance** (`tools.adam_checks`, U4).
   - CORE 1.0.0 has no ADaMIG rules. Thus the round's conformance step is a hand-written subset of ADaM CR v5.0 (39 rule ids, structural checks only).
   - ADAE and ADVS tasks read the input ADSL as context. Only the output is checked.
4. **Stage-2 traps and ledger** (`datagen.stage2_ledger`, U5, U7c).
   - Stage 2 starts from the variant's EXPECTED SDTM (ADR 0007).
   - ADAE and ADVS tasks also get the variant's expected ADSL as an input. The MANIFEST marks it `withheld_for: [adsl]`, so it never enters a run that derives ADSL.
   - Instances:
     - ADSL: C15 (ASK), C06 and C16 (FIX);
     - ADAE: C11 (FIX by the study rule);
     - ADVS: C10 and C14 (ASK) and C12, C13 (FIX). These last four are study-level (`subject: "*"`).
     - Cells are addressed by record key.
   - Carried stage-1 changes:
     - are attributed per dataset by key;
     - a record whose key moved keeps its key parts as cells;
     - ADSL columns merged into ADAE/ADVS are ledgered once, in ADSL.
   - `eval.diff --selfcheck dev --stage 2`:
     - every ledger cell resolves to one expected record and agrees;
     - every clean-vs-variant difference is attributed (dev: 9386 cells, 0 unattributed).
   - `docs/experiment/test-ledger-stage2.lock` seals the test ledger, its expected ADaM, the plan extract, `eval/diff.py` and the stage-2 metrics.
     - This lock is separate from the stage-1 lock.
     - It was re-sealed once, owner-approved (U7c).
5. **Eval changes for ADaM** (owner rulings U6, U7b).
   - Card entries match on variable and subject, whichever dataset they name.
   - A study-level instance matches any entry on the variable.
   - An entry without a subject is partial (judge).
   - A task ends when every value is right and only the card fails (`stopped: values_correct_card_failed`).
   - Floating-point cells of ADaM datasets compare at 12 significant digits: equal formulas in another order differ in the last binary digit (PCHG: 1188 of 10966 values).
   - SDTM stays exact.
6. **Runner** (U6, U7d).
   - `stage: 2` configs.
   - adam-deriver prompt v1 and task template v3.
   - The ADaM checks replace CORE in the round.
   - A session ended by the service (for example `usage_limit_reached`) invalidates the run.
   - The transcript audit flags only real absolute paths.
7. **Pre-registered stage-2 metrics** (`agent/metrics/stage2-v1.yaml`, owner-approved U7c):
   - M1, M2, M3, M5 per dataset;
   - M1 without the study-level ASK cells (C10, C14).

## Evidence: dev runs (n = 1 per cell)
| Task | sonnet | opus |
|---|---|---|
| ADSL, clean | accepted R1 ($1.34) | accepted R1 ($2.50) |
| ADSL, dev | not accepted in 3 rounds (card wording); invalid (2 blocked writes outside the run) | accepted R2 ($4.90) |
| ADAE, dev | accepted R3; invalid (1 blocked write outside the run) | accepted R3 ($4.37) |
| ADVS, dev | not accepted; invalid (R3 ended by the usage limit) | not accepted; invalid (R3 ended by the usage limit) |

What the runs show:
- **The failures trace to the rules, not to engine use.**
  - ADAE: both models read D-019's "ADURN = AENDT − ASTDT + 1 when not negative" as "missing when negative" (1 record). The reference gives the negative difference.
  - ADVS: both models lost about 4000–6000 cells on the unruled baseline (opus by Baseline visit; sonnet with summary records as baselines). For comparison, C10 itself is 1452 cells.
  - Both models listed every one of these questions in `decisions_needed`.
- **ASK handling works as designed:** C14 was logged with a different default (CHG = 0). So the value failed and the card matched.

## Consequences
- **Owner decision (2026-12-12): no rule changes and no reruns until clinical programming experts have answered** `docs/experiment/expert-questions.md`.
  - The questions cover baseline definition, change at baseline, duration wording, partial dates, visit windows and conflicting sources.
  - D-019 and the baseline rule are the first candidates.
- **Design lesson for rules:**
  - An open rule keeps one trap measurable. When the rule drives many derived variables, this costs far more than the trap.
  - Unrule only the trap's own question (for C10: whether a date-only record on the first-dose day is pre-dose). State the rest.
- **Reusable conventions** (see the section below):
  - The derivation questions that recur in every ADaM dataset are parameters of the engine (yamaa) and of admiral, not free text.
  - A study-agnostic conventions file is the candidate for the next phase.
- **Residual risks.**
  - ADVS has no valid dev run. Stage-2 harness evidence is n = 1 per model and dataset.
  - The ADaM checks are a 39-rule subset. P21-class checks are not reproduced.
  - `tools.adam_checks` reads the input ADSL since e74e467 without a version bump. Records before and after carry the same version string.
  - The test stage-2 bundle (`inputs-stage2/test`) is not built. Build it before any test run.

## Reusable conventions: how admiral and yamaa settle the recurring questions
The same questions come back in every ADaM dataset. Both tools turn them into explicit parameters. A study then states a value instead of writing prose.

Sources:
- admiral 1.6.1 reference pages and the `ad_adsl.R`, `ad_adae.R` and `ad_advs.R` templates on the main branch (pharmaverse.github.io/admiral/cran-release);
- yamaa 0.9.0 `yamaa.schema("spec")` (rule ids in parentheses).

The column "This study" shows what the reference data does.

| Question | admiral | yamaa 0.9.0 | This study |
|---|---|---|---|
| Baseline candidates | `derive_var_extreme_flag` inside `restrict_derivation`, `filter = !is.na(AVAL) & ADT <= TRTSDT & !is.na(BASETYPE) & is.na(DTYPE)` | `baseline_flag`: `date`, `reference`, `source` (missing value not eligible), `window.filter` (WINDOW-9) | collected records only, by date, any visit — **unruled** (C10) |
| Dose-day record counts as pre-dose | `ADT <= TRTSDT` (on or before) | `inclusive`, default true (WINDOW-9) | on or before — **unruled** (C10) |
| Tie order and which wins | `order = exprs(ADT, VISITNUM, VSSEQ)`, `mode = "last"`, per `STUDYID, USUBJID, BASETYPE, PARAMCD` | `window.order_by` (default the date), last row wins (WINDOW-9) | same as admiral |
| BASE on every record | `derive_var_base`, `filter = ABLFL == "Y"`, error on two baselines | `locf` or a lookup on the flagged row (WINDOW-8) | D-022 |
| Change at baseline | `derive_var_chg` gives 0 on the baseline record; the template restricts to `AVISITN > 0` | an expression | null — **unruled** (C14) |
| Percent change, BASE = 0 | `derive_var_pchg`: `(AVAL - BASE) / abs(BASE) * 100`, NA when BASE = 0 | an expression | D-022; formula order matters at the last digit (eval: 12 significant digits) |
| Partial date completion | `derive_vars_dt(m)`: `highest_imputation` (n < D < M < Y), `date_imputation` first/last/mid, `time_imputation` | `impute`: `day` first/last/1–31, `month`, `time` first/last (TIME-8, TIME-10) | extract study rule (AE start), D-019 (AE end), D-018 (death) |
| Bounds on the completed date | `min_dates` / `max_dates`: only bounds inside the collected range count | `not_before` / `not_after`: a bound outside the collected interval is ignored (TIME-9) | AE start ≥ TRTSDT; AE end ≤ DTHDT, EOSDT |
| Imputation flag | `flag_imputation = "auto"`: D, M (and H for time) | `imputation_flag`, `part` date or time (TIME-18) | ASTDTF/AENDTF, ASTTMF/AENTMF |
| Duration with end before start | `compute_duration(add_one = TRUE)`: +1 only when non-negative; negative result, not NA | `calendar_duration`: negative after a leading minus (TIME-24); +1 is the spec's | negative, no +1 — D-019 wording is ambiguous |
| Treatment-emergent | `derive_var_trtemfl`: ordered cases; NA start date gives "Y"; `end_window` days after TRTEDT | an expression | extract study rule, 30-day window |
| On treatment | `derive_var_ontrtfl`: `ref_end_window`, `filter_pre_timepoint = AVISIT == "Baseline"` | an expression | D-022 |
| Summary records | `derive_summary_records`, `by_vars` include ADT, `filter_add = !is.na(AVAL)` | an aggregate on a group (`aggregate`) | extract study rule (C13) |
| Visit assignment | collected VISIT, or a study window dataset joined by ADY (no windowing function: "study-specific") | `window_spec` partitions only | as collected, plan 8.2 (C12) |
| Spec format | metacore keeps the spec as tables with derivation **text**; xportr applies types, labels and order. No executable derivation format | the spec is executable | rulings in prose (`pipeline/decisions/`) |

**What carries over to a new dataset or study.**
1. Each row above is one convention.
   - A study fills in the value once. A new BDS or OCCDS dataset reuses it.
   - These are the questions to answer before the first spec. An agent should ask them when the plan is silent.
2. admiral's programming strategy (admiraldev "Programming Strategy"):
   - one derivation per variable;
   - no hard-coded conditions;
   - restrict a generic derivation to a subset (`restrict_derivation`); do not write special cases.

   This matches our audit rule (ADR 0004): no expected values or subject lists in specs.
3. admiral's imputation rules:
   - always flag;
   - never change a collected component;
   - bounds act only inside the collected interval;
   - derive the date from the imputed datetime so both agree.
4. Neither tool settles the study choices (baseline definition, change at baseline, windows, treatment end with a missing date).
   - Each study must write them down.
   - The D-019 ambiguity and the ADVS baseline losses exposed this gap.

**Candidate for the next phase (not decided):** a study conventions file.
- It has one entry per row above, with the value and its source (plan section, ruling or reference convention).
- The judge derivation, the agent bundle and the trap catalog would read it.
- Each stage-2 ASK trap would leave exactly one entry open.

## P4b gate (2026-12-12): passed for the judge side and the harness; agent evidence incomplete (owner-deferred)
| Gate item | Result | Evidence |
|---|---|---|
| Judge-side ADaM 0-diff in scope | ADSL 80/80, ADAE 273/273 and 319/319, ADVS 10966/10966 and 11493/11493 rows; 0 differing cells, 0 unpaired | `datagen.reference_derive_adam --pool pool80`, `--pool test80` |
| Coverage gate | every reference column has a basis | `reference_derive_adam` refuses on gaps |
| ADaM conformance subset | reference ADaM passes; one mutation test per rule | `tools.adam_checks`, `tests/test_adam_checks.py` |
| Stage-2 ledger self-check (dev) | 9386 ledger cells ok; 0 unattributed clean-vs-variant differences | `eval.diff --selfcheck dev --stage 2` |
| Locks | stage 1 match; stage 2 match | `datagen.inject_traps --check`, `datagen.stage2_ledger --check` |
| Live stage-2 runs record completely | 8 runs; valid: clean ADSL ×2, dev ADSL opus, dev ADAE opus; invalid with recorded reasons: blocked writes (sonnet ADSL, ADAE), usage limit (ADVS ×2) | `experiments/<run_id>/record.json` (local) |
| pytest | Windows 430 passed, 1 skipped; Linux 429 passed, 2 skipped (no git, no CORE) | `uv run pytest`; Docker image |
| Windows/Linux parity | 24 results, 0 differences | `tools.parity compare` |
| Path scan | 0 findings | `tools.check_no_local_paths` |
| Open (owner decision 2026-12-12) | ADVS has no valid run; D-019 wording and the baseline rule wait for expert answers; no reruns until then | `docs/experiment/expert-questions.md` |

## Addendum (2026-12-12, after the gate): define-vs-data check and difference-reason register
Taken from the comparison with R Consortium Submissions Pilot 7 (same engine; reproduction of submitted data).
- **Difference-reason register** (`eval.reasons`).
  - Every differing cell of a round gets one reason. The reasons, in order:
    - trap cell (TRAP_MISHANDLED);
    - an upstream variable of the same record differs (CASCADE);
    - a root difference under an open study convention (INPUT_AMBIGUOUS, with the CV ids);
    - missing column or record (OUTPUT_MISSING);
    - the judge's `judge.yaml` (CLAUDE.md causes);
    - else UNATTRIBUTED.
  - The runner writes it per round (values-free; totals only on test).
  - `--backfill` recomputes earlier runs. Backfill of the 8 stage-2 dev runs: 0 unattributed cells.
  - Cascades are checked before conventions. Otherwise CHG differences caused by BASE are blamed on CV-21 (C14).
- **Agent-written define** (owner decision: the agent declares the metadata).
  - yamaa specs carry define metadata (column `submission`: core, mandatory, length, significant_digits, codelist, origins, method; dataset submission and keys).
  - Spike findings:
    - in ADaM every column needs `core` (Req, Cond or Perm) and an explicit `mandatory`;
    - floats need `length` and `significant_digits`;
    - an Assigned origin takes no source;
    - the engine enforces mandatory (SUB-11), codelists (CT-7), lengths (CHECK-8) and keys at run time;
    - `yamaa submission` needs `define` and `transport`.
  - `ctool engine submission` composes the project's define.xml (agent tool; paths confined like `run`).
  - `tools.define_check`: define-vs-data consistency read from the two artifacts only (DEFINE-DD01..DD10: dataset and column coverage, mandatory, keys, length, codelist, data type, origin/method, no define).
    - The runner composes the define after each engine run.
    - It adds the findings to the round's conformance summary (the agent sees them).
  - `eval.define_agree` (judge-side, never shown): the agent's define against the expected data: described, type, length, mandatory, codelist, keys.
    - Codelist applies only where the pilot ADaM define binds one.
    - That define overlaps our data only partly: ADSL 19 of 48 variables.
  - Enabled per run config (`define: true`, stage 2, task-stage2.v5). Earlier runs stay comparable.
  - Pre-registered as M6 (define consistency) and M7 (define agreement) in `agent/metrics/stage2-v1.yaml`.
  - The stage-2 lock now also covers `tools/define_check.py`, `eval/define_agree.py` and `eval/reasons.py`.
- **Not taken (noted for later):**
  - Pilot 7's layered specs across data cuts map onto a dataset layer below the study conventions file.
  - Its pairing fallback for records without a unique key (row number over a stated order, or a multiset comparison) would change `eval/diff.py`, which is sealed.
  - Neither is needed for the current single cut.
