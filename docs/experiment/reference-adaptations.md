# Reference adaptations and the 80-subject pool (P1 U4)

- **Tool:** `datagen/adapt_reference.py`. It is judge-side and reads and writes only under `$REFERENCE_DIR`.
- **Rulings:** `reference-gap-report.md` → "Checkpoint rulings" (owner, 2026-12-11).
- **Principle:** only the transformations listed here are applied, and each one is logged with counts. Collected values are never changed; a test (`test_collected_data_untouched`) guards this.

## Rules
| ID | Ruling | Change | Rows changed (full reference) |
|---|---|---|---|
| RA01 | A2 | DM: for subjects with ARMNRS = SCREEN FAILURE, set ARM, ARMCD, ACTARM and ACTARMCD to null. ARMNRS is kept. | 52 per column |
| RA02 | A2 | ADaM: for the same subjects, null the arm and treatment cells (ARM, ARMCD, ACTARM, ACTARMCD, TRT01P, TRT01A, TRTP, TRTA) that hold their original screen-failure label or code | ADSL: 52 per column, for ARM, ARMCD, ACTARM, ACTARMCD, TRT01P and TRT01A. ADAE and ADVS: none. |
| RA03 | A3 | SUPPDM: drop the records with QNAM ITT or SAFETY. EFFICACY and COMPLT8/16/24 stay. | 508 rows removed |

- **Accepted gaps.** These are not adapted, by the owner's ruling.
  - EPOCH is absent. It is recorded as `diff_ignore_columns: [EPOCH]` in the pool manifest, for the P4 diff.
  - A4–A7, B and C, as listed in the gap report.

## Pool
- **Size and seed:** 80 subjects, seed `20261211`, recorded in `$REFERENCE_DIR/pool80/MANIFEST.json` (judge-only).
- **Strata:** the **original** planned × actual arm codes, so screen failures and the natural ARM ≠ ACTARM subjects (C06) are represented.
- **Allocation:** proportional, by largest remainder.

| Planned | Actual | Available | Drawn |
|---|---|---|---|
| Pbo | Pbo | 86 | 22 |
| Xan_Hi | Xan_Hi | 72 | 19 |
| Xan_Hi | Xan_Lo | 12 | 3 |
| Xan_Lo | Xan_Lo | 84 | 22 |
| Scrnfail | Scrnfail | 52 | 14 |

- **Datasets:** every dataset is subset to these subjects.
  - Pool rows: SDTM DM 80, AE 273, SUPPAE 273, SUPPDM 173, EX 155, DS 219, SV 905, VS 7584. ADaM ADSL 80, ADAE 273, ADVS 16617.
  - Datasets left empty are **omitted**: SUPPDS, whose 3 records belong to subjects not drawn. An empty SUPPDS XPT had made CORE fail to build its evaluation datasets (execution errors rose from 50 to 155). Empty datasets are not submitted anyway.

## Verification (CORE SDTMIG 3.4 on the pool, `--ct sdtmct-2026-09-25`)
- **Gone (the adaptation targets):** CORE-000115, -000121, -000191 (A2) and CORE-000211 (A3).
- **Also gone, because no affected subject was drawn:** CORE-000552, -000774, -000841, -002076 (B-category data findings).
- **No new findings.**
- **Execution errors are the same 50 rules as on the full reference.**
- **Status counts:** 239 SUCCESS, 24 ISSUE REPORTED, 50 EXECUTION ERROR, 249 SKIPPED.
