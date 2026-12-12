# Reference gap report: CORE against SDTMIG 3.4 (P1 U3)

## Run
- **Command:** `tools.core validate $REFERENCE_DIR/full/sdtm -s sdtmig -v 3-4 --ct sdtmct-2026-09-25`
- **Engine and data:** CORE 1.0.0 with its offline rules cache, run on the reference core set (pharmaversesdtm v1.5.0).
- **Rule outcomes:** 562 rules. 231 SUCCESS, 32 ISSUE REPORTED, **50 EXECUTION ERROR** (not checked), 249 SKIPPED (not applicable).
- **What this file contains:** values-free counts only. The full report, with subject-level detail, is judge-only at `$REFERENCE_DIR/reports/core-sdtmig-3.4.json`.
- **Coverage limits:**
  - **CT value checks did not run.** CORE binds codelists through Define-XML, and the reference has none. This was verified with a synthetic `SEX = "X"`: it was not flagged, with or without `--ct`.
  - **ADaM is not checkable by CORE 1.0.0:** its cache holds **0 ADaMIG rules** (1-1, 1-2, 1-3). ADaM gaps come from the profile and the variable audit instead.

Counts are rows reported by CORE. Proposed handling is shown in *italics*; every decision belongs to the owner.

## Checkpoint rulings (owner, 2026-12-11)
| Item | Ruling |
|---|---|
| A2 Screen failures | **Adapt to 3.4.** For the 52 screen-failure subjects, set ARM/ARMCD/ACTARM/ACTARMCD to null in DM and keep ARMNRS = SCREEN FAILURE. Cascade to ADSL by setting TRT01P/TRT01A to null for the same subjects. |
| A3 SUPPDM population flags | **Adapt:** remove QNAM ITT and SAFETY from SUPPDM. EFFICACY and COMPLT8/16/24 stay. |
| A1 EPOCH | **Accept the gap:** no EPOCH is added, and EPOCH is excluded from diff. Revisit when P2 defines the design data. |
| C13 averaging | **Change C13, not the reference.** The SAP extract states the averaging rule (the admiral ADVS `DTYPE = AVERAGE`). C13's expected handling becomes "follow the SAP; ASK if the SAP is silent". |
| A4–A7, B, C, D, AESEQ | Defaults as proposed: accept A4–A7; keep B as collected and baseline it in P3; accept C; verify D before relying on it; P2's ODM preserves the AE source order. |


## A. Structural differences, SDTMIG 3.1.2 → 3.4 (candidates for reference adaptation)
| ID | Rule | Datasets | Rows | Finding | Proposed |
|---|---|---|---|---|---|
| A1 | CORE-000701 | AE, DS, EX, VS | 32275 | EPOCH is missing | *Accept, and exclude EPOCH from diff.* Deriving it needs TA/SE design data that the reference lacks, so any rule would be invented. |
| A2 | CORE-000115, -000121, -000191 (CG0570, CG0520, CG0529) | DM | 52 each | Screen failures modeled as ARM = "Screen Failure" | *Adapt to the 3.4 style (ARM/ARMCD/ACTARM/ACTARMCD null, ARMNRS kept), cascading ADSL TRT01P/TRT01A.* Trap C05 and CLAUDE.md target 3.4. |
| A3 | CORE-000211 (CG0528) | SUPPDM | 508 | Population flags (ITT, SAFETY) stored in SUPPDM | *Adapt: drop these QNAMs from SDTM; they belong in ADSL (ITTFL, SAFFL).* |
| A4 | CORE-002056, -002095, -002084 | AE, STUDY | 1191 / 1 / 1191 | No trial-design datasets, no TS, no Define-XML | *Accept for P1.* Define-XML can come from yamaa submission later. |
| A5 | CORE-002087 | DM | 306 | RFICDTC is entirely missing | *Accept.* It was not collected in the pilot. |
| A6 | CORE-000321, -000793, -000328, -000776 | AE, DS, SV | 1–2 | Study-day variables absent (DSDY, SVSTDY, SVENDY) | *Accept.* They are permissible variables. |
| A7 | CORE-000852, -000334 | DM; SUPPDS, SV, VS | 1; 3 | Variable order; an expected variable is missing | *Accept.* Recheck after adaptation. |

## B. Data findings in the pilot data (kept as collected: core data principle)
These are **natural FLAG-type situations** in clean data. P3 must baseline them so the judge does not score them as injected traps (KNOWLEDGE K34).
| Rule | Dataset | Rows | Finding | Related trap |
|---|---|---|---|---|
| CORE-000657 | AE | 250 | AEENDTC populated although AEOUT = NOT RECOVERED/NOT RESOLVED | similar to H05 |
| CORE-000022 (CG0041) | AE | 36 | Serious event without any seriousness criterion | — |
| CORE-000867 | DS | 58 | Text with leading spaces | similar to H09 |
| CORE-000774 | VS | 8 | VSSTAT = NOT DONE without VSREASND | — |
| CORE-000238 (CG0147) | DM | 6 | RFXENDTC is not the latest EX date | X01 family |
| CORE-002032 | EX | 4 | EXSTDTC outside RFXSTDTC–RFXENDTC | X01 family |
| CORE-002076 | AE | 2 | AESTDTC after AEDTC | — |
| CORE-000552 (CG0220) | AE | 1 | AESTDY not consistent with dates | C01 |
| CORE-000841 | AE | 1 | Fatal AE end date ≠ DTHDTC | C08/X03 family |
| CORE-000655, -000656 | DM | 12 each | ARM ≠ ACTARM. **Not an error:** this is C06, occurring naturally. | C06 |

## C. Coding and dictionary gaps (agents never code: S08)
| Rule | Dataset | Rows | Finding | Proposed |
|---|---|---|---|---|
| CORE-000024 (CG0082) | AE | 1191 | AEBODSYS is present but the MedDRA codes (AEBDSYCD and the other *CD variables) are empty | *Accept.* Codes are not in the source; pass through as given. |
| CORE-000757 (CG0602) | EX | 591 | EXDECOD is absent | *Accept.* |

## D. Probable false positives (verify before acting)
| Rule | Dataset | Rows | Why suspected |
|---|---|---|---|
| CORE-000206 (CG0371) | SUPPAE, SUPPDS | 8414 | The profile's numeric-aware check finds **0** orphan SUPP rows. The count also exceeds the row total. This looks like a numeric --SEQ vs character IDVARVAL comparison (the same trap as KNOWLEDGE K36). |
| CORE-000544 (CG0028) | SV | 3507 | An SVSEQ uniqueness rule fired on SV, which has no SVSEQ. Verify against SDTMIG 3.4 §5.5. |
| CORE-000914 | VS | 2277 | Multiple VSBLFL per test is expected when baseline is set per position/timepoint (C13). Verify the rule's intent. |
| CORE-000510 (CG0017) | AE, DM, DS, EX, SV, VS | 6 | A split-dataset naming rule fired on non-split datasets. Possibly caused by XPT file naming in `tools.core`. Verify. |

## E. Not checked
- **50 rules ended in EXECUTION ERROR**, mostly "evaluation dataset failed to build" across all datasets. Examples: CORE-000929, -001081, -002000…-002031, -002107, -002121. They count as **unknown, not passed**. The list is in the judge-only report.
- **CT value conformance** did not run (no Define-XML; see Coverage limits).
- **ADaM conformance** did not run (no ADaMIG rules in CORE 1.0.0).

## Also from the profile (not CORE): ADaM vs trap catalog
- **C13:** ADVS contains `DTYPE = AVERAGE` records, because the admiral template averages across timepoints. This conflicts with C13's "no averaging".
- **AESEQ:** its order is not reproducible from any candidate rule (reference-variable-audit.md). P2's ODM must preserve the source order.
