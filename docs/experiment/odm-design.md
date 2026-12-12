# Clean ODM design (P2 U1)

- **Generator:** `datagen/build_odm.py`, with `datagen/odm_design.yaml` as its design.
- **Judge-side:** the design file is the answer key (CRF item → SDTM variable). It is never part of an agent run.
- **Output:** `$REFERENCE_DIR/inputs/odm/clean.xml`, an ODM 1.3.2 **Snapshot** with no transactions (S01 is ENGINE_LIMIT).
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
- **Unscheduled:** visits named "UNSCHEDULED …" become repeats of `SE.UNSCHED`, numbered in subject date order. Their VISITNUM is left to stage 1 (trap S04).
- **Subject key:** SubjectKey = `SITEID-SUBJID`. USUBJID is derived in stage 1.

## Values
- Values are taken as collected. Floats use the shortest exact representation. Missing values produce no ItemData.
- DataType is inferred from the values written: date, partialDate, datetime or partialDatetime for `--DTC`; integer or float for numbers; text otherwise.
- Codelists list the CT submission values observed (owner ruling: S05 coding is injected in P3).

## Verification (pool80, 2026-12-11)
- **Lossless.** Read back with `yamaa.read_odm` and compared with the pool: 47 variables, 31957 ItemData, **0 mismatches, 0 unclaimed items, 0 uncovered cells**.
- **Deterministic.** A rebuild gives the same sha256.
- **Shape.** 80 subjects, 20 scheduled events, 31 unscheduled visit instances.
