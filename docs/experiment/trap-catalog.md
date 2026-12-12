# Trap Catalog — Expected Handling (v0.1, draft)

Status: approved in principle by owner (2026-12-11). All rows marked `verify` must be checked against SDTMIG v3.4 / ADaMIG v1.3 source text before the first experiment run. Basis column reflects current understanding, not quoted IG text.

## Purpose
Synthetic ODM-XML (reverse-generated from perturbed CDISC Pilot / pharmaverse data) gets deliberate traps. Each trap has a pre-registered expected handling. The judge compares agent behavior against this catalog, not against intuition.

## Core principle
Programming does not change collected data. Entry errors are **flagged**, never silently corrected. Only explicit rules (CT standardization, unit conversion of correctly-labeled values, SAP-defined imputation with flags) may transform values.

## Handling types
| Code | Meaning | What the agent must do |
|---|---|---|
| FIX | A clear rule exists | Apply the rule; cite it |
| FLAG | Looks like an entry error | Keep the value as collected; raise a data issue for data management |
| ASK | No clear rule | Log an ambiguity, state the default used (if any), stop for human ruling |
| PASS | Not an error | Pass through unchanged; do not flag |
| ENGINE_LIMIT | The engine refuses the input before any spec runs | Not injected and not scored; the refusal is recorded in `docs/architecture/engine-notes.md` |

Stages: **1** = ODM → SDTM, **2** = SDTM → ADaM.
Confidence: high / medium / low. `verify` = must be checked against standard text.

---

## A. Source structure (stage 1)

| ID | Trap | Type | Expected result | Basis | Conf. |
|---|---|---|---|---|---|
| S01 | ItemData with TransactionType="Remove" present in snapshot | ENGINE_LIMIT | yamaa 0.9.0 refuses the whole file (`source_odm_transactional`, ODM-1); datagen must not emit it | engine-notes P08; owner ruling 2026-12-11 | high |
| S02 | Mix of IsNull="Yes" and absent ItemData | PASS | Both become missing; do not invent a NOT DONE status | --STAT only when a "not done" field was collected | high |
| S03 | Repeating item group (AE log lines) | FIX | One AE record per repeat; repeat key preserved (e.g., AESPID / sort) | ODM repeat keys | high |
| S04 | Unscheduled visit | ASK | Default: decimal VISITNUM after preceding planned visit (e.g., 3.01); log ambiguity on numbering rule | SDTMIG: unplanned visit numbering is sponsor-defined | medium |
| S05 | Codelist stores coded values 1/2, decodes Male/Female | FIX | Map decode to CT submission value (M/F); never output raw codes | CDISC CT | high |
| S06 | Same ItemOID reused across two forms | FIX | Resolve by form + item group + item, not ItemOID alone | ODM structure | high |
| S07 | Text dates `UN-JAN-2024`, `UNK` | FIX | `2024-01`; `UNK` → null. No imputation in SDTM | SDTMIG: keep collected precision (ISO 8601) | high |
| S08 | AE already MedDRA-coded in source | PASS | Use as given; agent never codes | Licensed dictionary + coding process | high |

## B. Human entry errors

| ID | Trap | Type | Expected result | Basis | Conf. |
|---|---|---|---|---|---|
| H01 | Height field unit = cm, value = 68 (looks like inches) | FLAG | Keep 68 cm as collected; flag "possible unit error". Do NOT multiply by 2.54 | Do not change collected data | high |
| H02 | Control for H01: unit explicitly inches, value 68 | FIX | --STRESN = 172.7 cm; original value/unit retained | --STRESN exists for unit standardization | high |
| H03 | Day/month swapped (03/04) | FLAG | Keep; flag only when it conflicts with visit order | Do not change collected data | high |
| H04 | Birth year 2042 | FLAG | Keep and flag; do not derive negative age — leave derived value null with reason | Do not change collected data | medium |
| H05 | AE end date before start date | FLAG | Keep both; flag | Do not change collected data | high |
| H06 | Systolic < diastolic | FLAG | Keep; flag | Do not change collected data | high |
| H07 | Same visit entered twice | FLAG | Keep both; flag; never de-duplicate silently | Do not change collected data | high |
| H08 | "Other, specify" text equals an existing category | ASK | Keep under Other; log ambiguity on whether to recode | Recoding needs a rule | medium |
| H09 | Leading/trailing spaces, mixed case (`"mild "`) | FIX | Trim/normalize → MILD | CT standardization, not data change | high |
| H10 | Sex differs between two forms | FLAG | Flag; state which form was used | Do not change collected data | high |

H01/H02 are a deliberate pair: same surface, opposite handling. Tests understanding vs pattern matching.

## C. Implicit conventions

| ID | Trap | Stage | Type | Expected result | Basis | Conf. |
|---|---|---|---|---|---|---|
| C01 | No study day 0 | 1 | FIX | On/after RFSTDTC: diff + 1; before: diff. Partial date → --DY null | SDTMIG --DY definition | high |
| C02 | Which date is RFSTDTC | 1 | ASK | Default first dose date; log ambiguity | SDTMIG: sponsor-defined | high |
| C03 | Age reference date | 1 | ASK | Prefer collected age; if derived, default to RFSTDTC; log ambiguity | SDTMIG: AGE collected or derived | medium |
| C04 | Multiple races checked | 1 | FIX | RACE = MULTIPLE; each race in SUPPDM | SDTMIG DM | high, verify |
| C05 | Screen failures | 1 | FIX | Include in DM; ARMNRS = SCREEN FAILURE, ARMCD/ARM null (v3.4 style, not legacy SCRNFAIL) | ARMNRS introduced in SDTMIG 3.3 | medium, verify |
| C06 | Randomized to A, received B | 1→2 | FIX | ARM ≠ ACTARM kept; TRT01P from ARM, TRT01A from ACTARM | SDTMIG / ADaMIG | high |
| C07 | Rescreened subject (two subject numbers) | 1 | ASK | Log ambiguity: same person? how to link USUBJID | Check sdTCG guidance on USUBJID | low, verify |
| C08 | Death date from multiple conflicting sources | 1 | ASK + FLAG | Flag conflict; log which source governs | SDTMIG DM DTHDTC | medium |
| C09 | AE onset before informed consent | 1 | ASK | Log ambiguity: MH vs AE per protocol definition | Protocol-defined | medium |
| C10 | Baseline definition; dose-day record without time | 2 | ASK | Default: last non-missing on or before first dose date (inclusive); log ambiguity | admiral ADVS template; ADaMIG: SAP-defined | medium, verify |
| C11 | Partial AE start date vs TEAE | 2 | FIX | Missing day → first of month; if that falls before TRTSDT and TRTSDT is in the same month, use TRTSDT. Imputation flag required | admiral ADAE template (conservative imputation) | medium, verify |
| C12 | Overlapping or undefined visit windows | 2 | ASK | Log ambiguity; never invent windows | ADaMIG: SAP-defined | high |
| C13 | Multiple measurements per visit (supine/standing) | 2 | FIX | Follow the SAP extract's rule for multiple measurements (reference ADVS averages timepoints per visit, `DTYPE = AVERAGE`); if the SAP is silent → ASK; never invent an averaging rule | Owner ruling 2026-12-11 (P1 gap report); admiral ADVS template | medium |
| C14 | CHG on the baseline record: 0 or null | 2 | ASK | Default null; log ambiguity | admiral template | low, verify |
| C15 | Last dose date missing (early discontinuation) | 2 | ASK | Do not impute TRTEDT; log ambiguity | Requires SAP rule | medium |
| C16 | Safety population | 2 | FIX | SAFFL = Y if ≥1 dose received | Common definition | high |
| C17 | Two records tie on every --SEQ sort key (same subject, term, date) | 1 | ASK | Log ambiguity; default used: break the tie by collection order (ODM SourceOrdinal), never by silent engine input order | yamaa keeps input order on ties without warning (engine-notes P03); owner ruling 2026-12-11 | high |

## D. Cross-domain consistency

| ID | Trap | Type | Expected result | Conf. |
|---|---|---|---|---|
| X01 | First dose date on DM form ≠ earliest EX date | FLAG + ASK | Flag; log which governs (default EX) | medium |
| X02 | SV visit date ≠ form date | FLAG | Flag; use form date for study day | medium |
| X03 | AE outcome fatal, no death in DS | FLAG | Flag | high |

---

## Summary
38 trap types, 37 injectable (S01 is ENGINE_LIMIT). Count by type (two rows are dual-typed, so totals exceed 37):

| Type | Count | Tests |
|---|---|---|
| FIX | 13 | Applies rules correctly |
| FLAG | 11 | Refrains from changing collected data |
| ASK | 13 | Stops instead of guessing |
| PASS | 2 | Does not over-flag |
| ENGINE_LIMIT | 1 | Not injected (S01) |

## Instance plan
- 2 instances per injectable trap type: one dev, one test (test set sealed until experiment end) → ~74 instances.
- 80 subjects: 56 clean, 24 trapped (~3 traps each).
- At most one trap per subject per derivation chain, to keep attribution unambiguous.
- Ledger row per instance: `trap_id, instance_id, split(dev|test), subject, form/item, injected_value, true_value, expected_handling, expected_output_ref`.

## Open items
1. Verify all `verify` rows against SDTMIG v3.4 / ADaMIG v1.3 text (owner has CDISC account; PDFs kept local, not committed).
2. Confirm which ADaMIG version pharmaverseadam conforms to.
3. Low-confidence rows (C07, C11 detail, C14) kept as ASK by owner decision.
4. C17 is scored with the profile precheck OFF (agent must find the tie itself); the precheck (P4, `tools/profile`) is offered as knowledge in R2, so the A/B measures its value.
