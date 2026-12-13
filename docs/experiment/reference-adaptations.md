# Reference adaptations and the 80-subject pool (P1 U4)

- **Tool:** `datagen/adapt_reference.py`. It is judge-side. It reads and writes only under `$REFERENCE_DIR`.
- **Rulings:** `reference-gap-report.md` → "Checkpoint rulings" (owner, 2026-12-11).
- **Principle:** the tool applies only the transformations listed here and logs each one with counts. It never changes collected values. A test (`test_collected_data_untouched`) guards this.

## Rules
| ID | Ruling | Change | Rows changed (full reference) |
|---|---|---|---|
| RA01 | A2 | DM: for subjects with ARMNRS = SCREEN FAILURE, set ARM, ARMCD, ACTARM and ACTARMCD to null. Keep ARMNRS. | 52 per column |
| RA02 | A2 | ADaM: for the same subjects, set to null the arm and treatment cells (ARM, ARMCD, ACTARM, ACTARMCD, TRT01P, TRT01A, TRTP, TRTA) that hold their original screen-failure label or code | ADSL: 52 per column, for ARM, ARMCD, ACTARM, ACTARMCD, TRT01P and TRT01A. ADAE and ADVS: none. |
| RA03 | A3 | SUPPDM: drop the records with QNAM ITT or SAFETY. EFFICACY and COMPLT8/16/24 stay. | 508 rows removed |

- **Accepted gaps.** By the owner's ruling, these get no adaptation.
  - EPOCH is absent. The pool manifest records it as `diff_ignore_columns: [EPOCH]`, for the P4 diff.
  - A4–A7, B and C, as the gap report lists them.

## Pool
- **Size and seed:** 80 subjects, seed `20261211`, recorded in `$REFERENCE_DIR/pool80/MANIFEST.json` (judge-only).
- **Strata:** the **original** planned × actual arm codes. This way the pool includes screen failures and the natural ARM ≠ ACTARM subjects (C06).
- **Allocation:** proportional, by largest remainder.

| Planned | Actual | Available | Drawn |
|---|---|---|---|
| Pbo | Pbo | 86 | 22 |
| Xan_Hi | Xan_Hi | 72 | 19 |
| Xan_Hi | Xan_Lo | 12 | 3 |
| Xan_Lo | Xan_Lo | 84 | 22 |
| Scrnfail | Scrnfail | 52 | 14 |

- **Datasets:** the tool subsets every dataset to these subjects.
  - Pool rows: SDTM DM 80, AE 273, SUPPAE 273, SUPPDM 173, EX 155, DS 219, SV 905, VS 7584. ADaM ADSL 80, ADAE 273, ADVS 16617.
  - The tool **omits** datasets that become empty: SUPPDS, because its 3 records belong to subjects not drawn. An empty SUPPDS XPT had made CORE fail to build its evaluation datasets (execution errors rose from 50 to 155). Submissions do not include empty datasets anyway.

## Verification (CORE SDTMIG 3.4 on the pool, `--ct sdtmct-2026-09-25`)
- **Gone (the adaptation targets):** CORE-000115, -000121, -000191 (A2) and CORE-000211 (A3).
- **Also gone, because the draw has no affected subject:** CORE-000552, -000774, -000841, -002076 (B-category data findings).
- **No new findings.**
- **Execution errors are the same 50 rules as on the full reference.**
- **Status counts:** 239 SUCCESS, 24 ISSUE REPORTED, 50 EXECUTION ERROR, 249 SKIPPED.
