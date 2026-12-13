# Clean ODM design (P2 U1)

- **Generator:** `datagen/build_odm.py`. Its design is `datagen/odm_design.yaml`.
- **Judge-side:** the design file is the answer key (CRF item → SDTM variable). It is never part of an agent run.
- **Output:** `$REFERENCE_DIR/inputs/clean/odm/snapshot.xml` (one directory per variant since P3 U4a). It is an ODM 1.3.2 **Snapshot** with no transactions (S01 is ENGINE_LIMIT).
- **Judge-only provenance:** `$REFERENCE_DIR/odm/provenance-clean.json` maps every ItemData to its source row and variable.

## Layout
| Form | Event | Layout | Notes |
|---|---|---|---|
| F.DM Demographics | SE.COMMON | one group per subject | SITEID, BRTHDTC, AGE, SEX, race check-boxes (one per CT race value), ETHNIC, COUNTRY, DMDTC, DTHDTC, date of first dose (not submitted) |
| F.ELIG Eligibility | SE.COMMON | one group per subject | Sex as recorded at eligibility (not submitted) |
| F.RAND Randomization | SE.COMMON | one group per subject | ARMCD, with a codelist decoding to ARM. Absent for screen failures (RA01). |
| F.AE Adverse Events | SE.COMMON | repeating log | Repeat key = entry order = the reference's AESEQ order, so AESEQ is reproducible. MedDRA terms are present as coded (S08). |
| F.VISIT Visit | each visit event | one group | SVSTDTC (SVENDTC always equals it; stage 1 sets it) |
| F.EX Study Drug | visit event | one group | EXDOSE, EXSTDTC, EXENDTC. Stage 1 sets EXTRT and the dose descriptors. |
| F.DS Disposition | visit event | repeating group | DSCAT, DSSPID, DSTERM, DSDECOD, DSDTC, DSSTDTC |
| F.VS Vital Signs | visit event | **horizontal** | IG.VS_TPT (repeating per timepoint): SYSBP, DIABP, PULSE plus VSTPT, VSPOS, VSDTC. IG.VS_GEN: HEIGHT, WEIGHT, TEMP (+ location), VSDTC. Each test has its result and original unit. |

## Events
- **Scheduled:** every distinct (VISITNUM, VISIT) in SV, except unscheduled visits, becomes a scheduled event `SE.V<visitnum>`. This includes telephone and ECG visits with decimal numbers.
- **Unscheduled:** visits named "UNSCHEDULED …" become repeats of `SE.UNSCHED`, numbered in subject date order.
  - The EDC item `IT.VISIT.UNSVISNUM` carries their VISITNUM (owner ruling P2 U2, D-008).
  - P3 injects trap S04.
- **Subject key:** SubjectKey = `SITEID-SUBJID`. Stage 1 derives USUBJID.

## Values
- Values are as collected. Floats use the shortest exact representation. Missing values make no ItemData.
- The generator infers DataType from the values it writes:
  - `--DTC`: date, partialDate, datetime or partialDatetime;
  - numbers: integer or float;
  - otherwise: text.
- Codelists list the observed CT submission values (owner ruling: P3 injects S05 coding).

## Agent-visible metadata
- FileOID, study description, MetaDataVersion name and file name are neutral (`ODM.CDISCPILOT01.SNAPSHOT`, "Study build v1", `odm/snapshot.xml`).
  - They must not show the data's origin or whether traps were injected.
  - P3 trap versions use the same values.
- The runner copies `pipeline/decisions/` into runs as-is. So each ruling carries only id, question, ruling, who, date.
- Judge-side `datagen/decision_audit.yaml` holds the evidence, the trap links and why some variables stay unruled.
- A test scans the design, the rendered inputs and `pipeline/decisions/` for words that would leak: origin, traps, trap ids, ASK, zero-diff (P2 U3).

## Input bundle (P2 U3)
`datagen/build_inputs.py` writes `$REFERENCE_DIR/inputs/clean/`. It refuses to run if `odm/snapshot.xml` is stale.

| File | Arms | Content |
|---|---|---|
| `odm/snapshot.xml` | A, B | the ODM snapshot |
| `crf/blank.md` | A | rendered from the ODM metadata only: events, forms, item groups, items (OID, name, question, type, length, codelist), codelists |
| `crf/annotated.md` | B | the blank CRF plus an SDTM annotation per item (`DOMAIN.VARIABLE`, VS items `where VSTESTCD = …`) and notes that point to rulings (D-xxx) without restating them |
| `design/visit_schedule.parquet` | A, B | STUDYEVENTOID, VISITNUM, VISIT, VISITDY (scheduled events only) |
| `design/study_constants.parquet` | A, B | DOMAIN, VARIABLE, VALUE (EX dose descriptors, D-006) |
| `design/vs_tests.parquet` | A, B | VSTESTCD, VSTEST, VSSTRESU |
| `design/vs_timepoints.parquet` | A, B | VSTPT, VSTPTNUM, VSELTM, VSTPTREF |
| `design/supp_qualifiers.parquet` | A, B | RDOMAIN, QNAM, IDVAR, QLABEL, QORIG, QEVAL (ruled QNAMs only; no EFFICACY) |
| `design/README.md` | A, B | the same tables, for reading |
| `MANIFEST.json` | runner only | sha256 per file, generator source hashes, pool manifest hash, arm visibility |

- The design tables are Parquet (ADR 0003, owner ruling P2 U3). Each key must determine its columns, or the build fails. Tables carry no subject-level column.
- **What the A/B contrast measures.** ItemDef names and OIDs already carry SDTM names (a CDASH-style EDC; owner ruling P2 U3: keep). The aCRF adds the domain, the VS transposition key, the SUPP targets and pointers to rulings.
- **Reproduction (pool80):** joined back onto the pool, every table reproduces its variables with 0 differences:
  - VISITDY in SV/EX/VS;
  - VSTEST, VSSTRESU, VSTPTNUM, VSELTM, VSTPTREF;
  - SUPPAE/SUPPDM QLABEL, QORIG, QEVAL, IDVAR.

## Verification (pool80, 2026-12-11)
- **Lossless.** Read back with `yamaa.read_odm` and compared with the pool: 53 variables, 32134 ItemData (study design v2, P3 U1), **0 mismatches, 0 unclaimed items, 0 uncovered cells**.
- **Deterministic.**
  - Rebuilds in separate processes give the same sha256. So does the pool with every dataset's rows reversed.
  - ItemDef order follows the design.
  - Before the P2 U4 fix, polars `group_by` order leaked into ItemDef order. About 1 build in 3 differed (KNOWLEDGE K56).
- **Shape.** 80 subjects, 20 scheduled events, 31 unscheduled visit instances.

## Study design v2 (P3 U1)
- **CRF-only fields.** `crf_sources` in the design adds fields that SDTM does not carry. Their clean values are derived from collected data, so nothing is invented (owner ruling P3). They host traps H10, C04 and X01.
  - The eligibility sex is a copy of SEX.
  - The DM first-dose date is the earliest EXSTDTC. Screen failures have none.
  - The race check-boxes give one Y per CT race value and replace the single RACE item. DM.RACE is now an IG derivation from the boxes (`variable_coverage.yaml`).
- **Every designed field appears in the metadata,** even when nobody filled it in. Examples: unticked race boxes, date of death (pool80 has no deaths). The type comes from the variable name. The length comes from the codelist.
- **Frozen metadata.**
  - `build_odm` writes the clean build's DataType, Length and codelists to the judge-side `$REFERENCE_DIR/odm/metadata-clean.json`.
  - Trap variants render with it, so injected values never show in the metadata.
  - A test checks that the MetaDataVersion is byte-identical.
  - S05 and S07 change metadata on purpose. They will be declared exceptions (P3 U4).
- **X02 needs no new field.** VSDTC (the VS form date) equals SVSTDTC in all 7584 VS records. So X02 is injected as a mismatch.

## One study build for every pool (P3 U2)
- `adapt_reference` also draws the **test pool** `test80`:
  - 80 subjects, disjoint from pool80;
  - the same planned × actual arm strata;
  - seed 20261212.
- **Shared study build.** `build_odm.study` builds both pools. They must share the scheduled visits.
  - The ODM metadata is the **union** of the pools: codelists are combined, lengths take the maximum, and types are widened.
  - It is frozen in `$REFERENCE_DIR/odm/metadata-study.json`.
  - So the dev ODM shows the study-wide codelists, as a real CRF build would.
- **VSSTAT.** Every VS test now has "Not done" items. VSSTAT is collected in the test pool (8 records) and is always empty in pool80. Every designed field of the horizontal VS form now appears in the metadata.
- **Design tables** come from the union of the pools. Coverage and reproduction are checked on both pools: 0 gaps and 0 differences.
- The test pool ODM is rendered and checked lossless (80 subjects, 0 mismatches), but not written yet. Variants come in P3 U4.
- **SUPPDS** occurs only in the test pool and is outside the core CRF design. It is excluded from the zero-diff scope (`ignore_datasets`, owner ruling P3 U2).

## Study design v3 and the read-back view (P3 U4a)
- **Layout.** `$REFERENCE_DIR/inputs/<variant>/`. The move of the clean bundle to `inputs/clean/` was verified byte for byte: all 9 file hashes are unchanged.
- **CRF options and SUPP qualifiers that the pools never used.** The design declares them, and every variant has them:
  - `codelist_extra`: CL.AEOUT gains FATAL, RECOVERED/RESOLVED WITH SEQUELAE, RECOVERING/RESOLVING and UNKNOWN; CL.DSDECOD gains DEATH and OTHER.
  - `supp_extra`: SUPPDM RACE1–RACE5.
  - Why: an injected value that is a valid CRF option must never read as "not in the codelist". The codelist must not show a trap.
- **Read-back view.** The reference derivation now builds its collected view from `yamaa.read_odm` of the rendered ODM. This is the same file an agent gets:
  - every cell is the read-back value;
  - the visit comes from the study event, or from the EDC visit number on unscheduled visits;
  - line order comes from the repeat key;
  - the VS test code comes from the item OID.
  ARM is not ItemData, so it is now derived as the CL.ARM decode of ARMCD (D-005). Result: 0 differences on both pools. A test shows that a value removed from the ODM is missing in the view, even though the pool still has it.
