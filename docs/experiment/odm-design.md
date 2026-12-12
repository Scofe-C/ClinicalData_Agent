# Clean ODM design (P2 U1)

- **Generator:** `datagen/build_odm.py`, with `datagen/odm_design.yaml` as its design.
- **Judge-side:** the design file is the answer key (CRF item → SDTM variable). It is never part of an agent run.
- **Output:** `$REFERENCE_DIR/inputs/odm/snapshot.xml`, an ODM 1.3.2 **Snapshot** with no transactions (S01 is ENGINE_LIMIT).
- **Judge-only provenance:** `$REFERENCE_DIR/odm/provenance-clean.json` maps every ItemData to its source row and variable.

## Layout
| Form | Event | Layout | Notes |
|---|---|---|---|
| F.DM Demographics | SE.COMMON | one group per subject | SITEID, BRTHDTC, AGE, SEX, RACE, ETHNIC, COUNTRY, DMDTC, DTHDTC |
| F.RAND Randomization | SE.COMMON | one group per subject | ARMCD, with a codelist decoding to ARM. Absent for screen failures (RA01). |
| F.AE Adverse Events | SE.COMMON | repeating log | Repeat key = entry order = the reference's AESEQ order, so AESEQ is reproducible. MedDRA terms are present as coded (S08). |
| F.VISIT Visit | each visit event | one group | SVSTDTC (SVENDTC always equals it and is left to stage 1) |
| F.EX Study Drug | visit event | one group | EXDOSE, EXSTDTC, EXENDTC. EXTRT and the dose descriptors are left to stage 1. |
| F.DS Disposition | visit event | repeating group | DSCAT, DSSPID, DSTERM, DSDECOD, DSDTC, DSSTDTC |
| F.VS Vital Signs | visit event | **horizontal** | IG.VS_TPT (repeating per timepoint): SYSBP, DIABP, PULSE plus VSTPT, VSPOS, VSDTC. IG.VS_GEN: HEIGHT, WEIGHT, TEMP (+ location), VSDTC. Result and original unit are given per test. |

## Events
- **Scheduled:** every distinct (VISITNUM, VISIT) in SV except unscheduled visits becomes a scheduled event `SE.V<visitnum>`. This includes telephone and ECG visits with decimal numbers.
- **Unscheduled:** visits named "UNSCHEDULED …" become repeats of `SE.UNSCHED`, numbered in subject date order. Their VISITNUM is carried by the EDC item `IT.VISIT.UNSVISNUM` (owner ruling P2 U2, D-008); trap S04 is injected in P3.
- **Subject key:** SubjectKey = `SITEID-SUBJID`. USUBJID is derived in stage 1.

## Values
- Values are taken as collected. Floats use the shortest exact representation. Missing values produce no ItemData.
- DataType is inferred from the values written: date, partialDate, datetime or partialDatetime for `--DTC`; integer or float for numbers; text otherwise.
- Codelists list the CT submission values observed (owner ruling: S05 coding is injected in P3).

## Agent-visible metadata
- FileOID, study description, MetaDataVersion name and the file name are neutral (`ODM.CDISCPILOT01.SNAPSHOT`, "Study build v1", `odm/snapshot.xml`). They must not reveal the data's origin or whether traps were injected; P3 trap versions use the same values.
- `pipeline/decisions/` is copied into runs as-is, so each ruling carries only id, question, ruling, who, date. Evidence, trap links and why some variables stay unruled are judge-side in `datagen/decision_audit.yaml`.
- A test scans the design, the rendered inputs and `pipeline/decisions/` for words that would leak (origin, traps, trap ids, ASK, zero-diff) (P2 U3).

## Input bundle (P2 U3)
`datagen/build_inputs.py` writes `$REFERENCE_DIR/inputs/`. It refuses to run if `odm/snapshot.xml` is stale.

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
- **Reproduction (pool80):** joined back onto the pool, every table reproduces its variables with 0 differences: VISITDY in SV/EX/VS; VSTEST, VSSTRESU, VSTPTNUM, VSELTM, VSTPTREF; SUPPAE/SUPPDM QLABEL, QORIG, QEVAL, IDVAR.

## Verification (pool80, 2026-12-11)
- **Lossless.** Read back with `yamaa.read_odm` and compared with the pool: 48 variables, 31988 ItemData (after P2 U2/U3), **0 mismatches, 0 unclaimed items, 0 uncovered cells**.
- **Deterministic.** Rebuilds in separate processes give the same sha256, and so does the pool with every dataset's rows reversed. ItemDef order follows the design. Before the P2 U4 fix, polars `group_by` order leaked into ItemDef order and about 1 build in 3 differed (KNOWLEDGE K56).
- **Shape.** 80 subjects, 20 scheduled events, 31 unscheduled visit instances.
