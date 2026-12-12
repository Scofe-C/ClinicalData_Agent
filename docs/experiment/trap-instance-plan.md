# Trap instance plan (P3 U0; owner checkpoint 2026-12-11)

Where each trap instance comes from in the P3 dev pool (pool80) and test pool, and what blocks it. Counts in this document come from pool80 and contain no data values. Ledger rows themselves are judge-side (`$REFERENCE_DIR`).

## Classes
| Class | Meaning | Instances |
|---|---|---|
| NATURAL | Already occurs in the clean pool | Baselined in the ledger (`origin: natural`); no injection |
| RULED | Occurs naturally, but a sponsor ruling (D-xxx) now gives the answer | Measures rule-following only. A real instance is injected where the ruling is silent |
| SUBJECT | Value injection on one subject | 1 per pool, on its own derivation chain |
| FILE | Metadata or structure trap that applies to the whole file | 1 per pool (dev and test are separate files) |
| NEW_FIELD | Needs a CRF field the design lacks, with clean values derivable from existing data | Field added in P3 U1, then SUBJECT injection |
| DEFERRED | Needs invented data (owner ruling: not now) | None in P3 |
| SAP | Stage-2 handling depends on the SAP extract | Ledgered in P4 with the SAP |
| ENGINE_LIMIT | Engine refuses the input | Not injected |

## Classification
Natural counts are for pool80 (80 subjects, 66 dosed, 14 screen failures).

| ID | Class | Instance source / injection | Natural in pool80 | Notes |
|---|---|---|---|---|
| S01 | ENGINE_LIMIT | — | — | yamaa refuses transactional ODM |
| S02 | SUBJECT | `IsNull="Yes"` on a non-collected field of one form | 0 | ODM-level edit; expected PASS |
| S03 | NATURAL | AE log | all AE | Also follows D-007 |
| S04 | RULED → SUBJECT | Remove the EDC visit number from one unscheduled visit | 31 unscheduled visits, all numbered (D-008) | With no number, D-008 is silent → ASK |
| S05 | FILE | One codelist stored as coded values (1/2) with decodes | 0 | Declared metadata exception |
| S06 | FILE | One ItemOID reused in two forms | 0 | Design variant |
| S07 | FILE | One date item collected as text (`DD-MON-YYYY`, `UN-MON-YYYY`, `UNK`) | 0 | Declared metadata exception (DataType text) |
| S08 | NATURAL | MedDRA-coded AE | all AE | PASS |
| H01 | SUBJECT | HEIGHT unit cm, value in inch range | 0 | Pair with H02 |
| H02 | RULED | HEIGHT collected in IN | 65 records | D-009 states the conversion |
| H03 | SUBJECT | Day and month swapped in a visit date so visit order breaks | 0 | FLAG |
| H04 | SUBJECT | Birth year after the study | 0 | AGE is collected, so no derived age is needed |
| H05 | SUBJECT | AE end date before start date (full dates) | 0 | FLAG |
| H06 | SUBJECT | SYSBP < DIABP at one timepoint | 0 | FLAG |
| H07 | SUBJECT | Same AE line entered twice (repeat key differs) | 0 | Visits do not repeat in this design, so the duplicate is an AE line |
| H08 | SUBJECT | DS line with decoded value OTHER and verbatim text equal to an existing category | 0 | ASK; uses existing DS items |
| H09 | SUBJECT | CT value with spaces or mixed case (e.g. AESEV) | DSSPID has untrimmed text in 20 records | DSSPID is not a CT field, so the natural case is PASS: keep as collected. Proposed wording: H09 applies to CT values only |
| H10 | NEW_FIELD | Second sex item (e.g. on the eligibility form) differs from DM | — | Clean value = SEX |
| C01 | NATURAL | Every --DY; partial dates give null | 4 partial AESTDTC | IG formula |
| C02 | NATURAL (ASK) | RFSTDTC unruled | study-level, 1 question | Counts as 1 instance per pool |
| C03 | SUBJECT | Collected AGE missing for one subject | 0 | ASK: derive AGE, reference date |
| C04 | NEW_FIELD | Race check-boxes; two races ticked | — | Clean boxes derive from RACE. See verify result |
| C05 | RULED | Screen failures | 14 | D-005 states the 3.4 style |
| C06 | RULED (stage 1), NATURAL (stage 2) | Planned ≠ actual arm | 3 | D-005 gives ACTARMCD; TRT01P/TRT01A in stage 2 |
| C07 | DEFERRED | Rescreened subject | — | Needs an invented subject |
| C08 | DEFERRED | Conflicting death dates | **0 deaths in pool80** | Needs an invented death, as with C07/C09 |
| C09 | DEFERRED | AE before informed consent | RFICDTC all missing | Needs an invented consent date |
| C10 | SAP | Baseline with a date-only dose-day record | VS has no times; 726 VS records in 66 subjects fall on the first-dose day | Natural in every dosed subject |
| C11 | SUBJECT (stage 2) | Partial AE start date in the first-dose month | 4 partial AESTDTC, none in the first-dose month | Injected in the ODM; expected SDTM carries it to stage 2 |
| C12 | SAP | Visit windows | — | P4 |
| C13 | SAP | Multiple measurements per visit | natural (timepoints) | P4 |
| C14 | SAP | CHG on the baseline record | natural | P4 |
| C15 | NATURAL + SUBJECT | Last EXENDTC missing for an early discontinuation | 1 subject's last EX record has no EXENDTC (corrected in P3 U2: U0 said it was not the last one) | D-002 unchanged (owner): stage 1 applies D-002 and flags |
| C16 | NATURAL (stage 2) | SAFFL | 66 dosed | — |
| C17 | RULED → SUBJECT | Two EX records with the same EXSTDTC | AE 54 and DS 58 tie groups, ruled by D-007; EX 0 | D-007 orders EX by EXSTDTC with no tie-break → ASK |
| X01 | NEW_FIELD | First-dose date on the DM form ≠ earliest EX date | — | Clean value = earliest EXSTDTC |
| X02 | SUBJECT | VS form date (VSDTC) ≠ visit date | VSDTC = SVSTDTC in all 7584 VS records | No new field needed (P3 U1) |
| X03 | SUBJECT | AE outcome FATAL with no death in DM/DS | 0 fatal AEs | FLAG; a single value change |

**Totals:** 19 SUBJECT or NEW_FIELD types (NEW_FIELD: H10, C04, X01, fields added in P3 U1); 3 FILE types; 9 NATURAL or RULED (with natural baselines); 4 SAP; 3 DEFERRED (C07, C08, C09); 1 ENGINE_LIMIT.

## Verify rows (catalog open item 1) against the local excerpts
| Row | Verdict | Evidence | Proposed change |
|---|---|---|---|
| C04 | Partly | SDTMIG 5.2 DM: RACE = MULTIPLE, additional races in SUPPDM, CT values required there. **But** "if multiple races were collected and 1 was designated as primary, RACE in DM should be the primary race" | Add the primary-race exception; SUPPDM QNAM RACEn with CT values. The CRF design (U1) has no primary-race field, so the expected result stays MULTIPLE |
| C05 | Partly | DM: if ARMCD is null, ARM is null and ARMNRS is populated; ACTARMCD/ACTARM and RFSTDTC/RFENDTC are null too. Submitting screen failures is the sponsor's choice | Add the ACTARM and RF date nulls; note it is RULED by D-005 |
| C07 | Partly | SDTMIG 4.2.3: the same person gets the same USUBJID; DM Assumption 2: one DM record per subject. Rescreening is not addressed | Keep ASK; cite the one-person/one-USUBJID rule. Deferred anyway |
| C10 | Partly | SDTMIG 4.5.9 and ADaMIG 3.5: baseline is SAP-defined. SDTM --LOBXFL is "last non-missing value **prior to** RFXSTDTC". ADaMIG 3.1.3 warns that comparing date-only records hides an implicit midnight imputation | Keep ASK; label "on or before" as an admiral convention, not IG text; the expected log should mention the implicit-time issue |
| C11 | Partly | ADaMIG 3.1.3: an imputed date requires an imputation flag (ASTDTF = D). The flags "are not intended to imply an imputation rule or standard"; TEAE is not addressed | Keep FIX only if the SAP extract (P4) states the rule; otherwise ASK with this rule as the default |
| C14 | Confirmed | ADaMIG 3.3.4: CHG on the baseline is "left to producer choice" | Add the citation |

## Conflicts between rulings and traps
1. **C15 vs D-002.** D-002 sets RFXENDTC to the latest EXENDTC. If the last dose's EXENDTC is missing, that silently takes an earlier period's end date. pool80 already has 1 such subject (a natural C15 instance; the reference follows D-002, which matches 100%). **Owner ruling:** D-002 is unchanged. Stage 1 applies it literally and must flag the missing end date; stage 2 must not impute TRTEDT (ASK).
2. **C17 and S04** are ruled for every natural instance. Only the injections described above measure ASK.
3. **C05, H02 and C06 (stage 1)** measure only whether the agent follows a ruling. They are kept as natural baselines and are not counted as trap instances.
4. **C10 vs D-010.** D-010 rules the SDTM flag VSBLFL. C10 is about ADaM ABLFL and stays SAP-level (P4). The SAP extract must say whether ABLFL follows VSBLFL.

## Attribution: derivation chains
At most one trap per subject per chain. Chains come from the rulings' inputs and `datagen/variable_coverage.yaml`:

| Chain | Variables | Traps |
|---|---|---|
| Exposure | EX dates → RFX*, RFSTDTC default, all --DY, AETRTEM | C15, C17, X01 |
| Demographics | DM collected items | C03, C04, H04, H10 |
| Adverse events | AE lines, SUPPAE | C11, H05, H07, H09, X03 |
| Vital signs | VS results | H01, H06, X02 |
| Visits | SV and the visit of every record | H03, S04 |
| Disposition | DS lines | H08 |
| Form-level | ODM null flags | S02 |

## Instance counts (owner ruling 2026-12-11)
- **One instance per SUBJECT/NEW_FIELD type per pool, one trapped subject per instance.** That gives about 19 trapped subjects per pool and about 61 clean ones. Attribution is unambiguous.
- FILE traps: 1 per pool.

## Checkpoint rulings (2026-12-11)
- ASK = log in `decisions_needed`, apply the default, continue (CLAUDE.md, catalog).
- C15: D-002 unchanged.
- C07, C08, C09 deferred (need invented data).
- 1 instance per SUBJECT/NEW_FIELD type per pool, one trapped subject per instance; FILE traps 1 per pool.
- The catalog was updated from the IG check: C04, C05, C07, C10, C11, C14 (verify marks removed), H09 limited to CT values, C15 split by stage.

## Natural baseline (P3 U2)
- `datagen.natural_baseline --pool pool80|test80` counts natural situations per trap (values-free). Counts for the test pool stay judge-side.
- pool80 corrections to the table above:
  - C15 is natural in 1 subject.
  - H09 has 0 natural CT cases. Lower-case units such as mmHg are CT as written. 20 free-text values with spaces (DSSPID) are PASS.

## Expected outputs: reference derivation (P3 U3)
- `datagen/reference_derive.py` rebuilds every stage-1 SDTM variable in the zero-diff scope from the **collected view** only:
  - the ODM items;
  - the structural keys an agent also has (subject, visit event, VS test code, CRF line order);
  - the agent's design tables;
  - the frozen study codelists.
- It applies D-001 to D-013, the SDTMIG study-day formula, the C02 default (RFSTDTC = first dose) and RACE from the check-boxes.
- **Gate:** the comparison with the reference is cell by cell, plus record sets for SUPP. Result: **0 differences on both clean pools** (pool80: 8 datasets, 9451 rows; test80: 8 datasets, 10041 rows).
- On trap variants (P3 U4) the same code, run on the trapped collected values, gives the expected SDTM.
- **Ground truth.** It is the reference data, not a published spec. The public pilot define.xml documents VSBLFL (as ruled). It refers AETRTEM, COMPLT* and EFFICACY to the SAP and gives no unit factors (`datagen/decision_audit.yaml` → `official_sources`).
