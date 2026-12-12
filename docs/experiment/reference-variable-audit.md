# Reference variable audit (P1 U2)

Every SDTM variable in the reference core set, classified by where stage 1 can get it from.
- **Inputs to this audit:** the reference profile summary (`datagen/profile_reference.py`) and the IG excerpts.
- **No data values appear here.** Counts are taken from the values-free summary.
- **Source:** pharmaversesdtm v1.5.0 (CDISCPILOT01, declared SDTMIG 3.1.2).

## Classes
| Class | Meaning | Consequence for P2 (ODM) and P5 (zero diff) |
|---|---|---|
| COLLECTED | Entered on a CRF | P2 emits it as ODM ItemData |
| CODED | Dictionary-derived (MedDRA) and already present in source | P2 emits it as given. Agents never code (trap S08, CLAUDE.md). |
| ASSIGNED | A study constant or CRF design attribute | P2 puts it in ODM metadata or study config; stage 1 assigns it |
| DERIVED | Computed in stage 1 from other variables | Must be reproducible from ODM plus a written rule |
| DESIGN | Needs trial-design data that the reference does not include (no TA/TV/SE/TS) | P2 must supply design metadata, or the variable is excluded from diff |
| RISK | Reproduction is uncertain; see the notes | Needs a decision at the U3 checkpoint |

## DM (306 rows; 52 screen failures)
| Class | Variables |
|---|---|
| COLLECTED | BRTHDTC, SEX, RACE, ETHNIC, DMDTC, DTHDTC (3 non-missing) |
| ASSIGNED | STUDYID, DOMAIN, SITEID, COUNTRY, AGEU, SUBJID |
| DERIVED | USUBJID (STUDYID-SITEID-SUBJID pattern), RFSTDTC, RFENDTC, RFXSTDTC, RFXENDTC (from EX), RFPENDTC (from DS), DTHFL, AGE (C03), DMDY |
| RISK | ARM, ARMCD, ACTARM, ACTARMCD, ARMNRS: the pilot uses a "Screen Failure" **arm** in 3.1.2 style, which conflicts with C05. ARMNRS was added by pharmaverse. |
| (all missing) | RFICDTC, ACTARMUD |

## SUPPDM (1197 rows; DM-level, no IDVAR)
| Class | Variables |
|---|---|
| ASSIGNED | STUDYID, RDOMAIN, QLABEL, QORIG, QEVAL |
| DERIVED | USUBJID, QNAM/QVAL for ITT, SAFETY, EFFICACY, COMPLT8, COMPLT16, COMPLT24 |
| RISK | The population and completer flags follow pilot rules (for example EFFICACY on 234 of 254, COMPLT* by week). Stage 1 cannot reproduce them without the pilot SAP definitions. |

## AE (1191 rows)
| Class | Variables |
|---|---|
| COLLECTED | AETERM, AESEV, AESER, AEREL, AEOUT, AESCAN, AESCONG, AESDISAB, AESDTH, AESHOSP, AESLIFE, AESOD, AESTDTC (15 month-only and 11 year-only values), AEENDTC, AEDTC, AESPID |
| CODED | AELLT, AEDECOD, AEHLT, AEHLGT, AEBODSYS, AESOC. The code variables (AELLTCD, AEPTCD, AEHLTCD, AEHLGTCD, AEBDSYCD, AESOCCD) are **all missing**. |
| ASSIGNED | STUDYID, DOMAIN |
| DERIVED | USUBJID, AESTDY, AEENDY (C01; missing for partial dates) |
| RISK | **AESEQ:** no candidate order reproduces it. The best, start date then decoded term, matches 44% of subjects. It is reproducible only if P2 keeps the source record order, e.g. as the AE log-line repeat key. 295 groups in 139 subjects tie on (subject, decoded term, start date), so trap C17 already occurs in clean data. |
| (all missing) | AEACN |

## SUPPAE (1191 rows; IDVAR = AESEQ)
| Class | Variables |
|---|---|
| ASSIGNED | STUDYID, RDOMAIN, IDVAR, QNAM (AETRTEM only), QLABEL, QORIG, QEVAL |
| DERIVED | USUBJID, IDVARVAL (follows AESEQ, so inherits its risk), QVAL (treatment-emergent flag: an ADaM-like derivation inside SDTM) |

## EX (591 rows)
| Class | Variables |
|---|---|
| COLLECTED | EXDOSE, EXSTDTC, EXENDTC |
| ASSIGNED | STUDYID, DOMAIN, EXTRT, EXDOSU, EXDOSFRM, EXDOSFRQ, EXROUTE |
| DERIVED | USUBJID, EXSEQ (= order by EXSTDTC, 100%), EXSTDY, EXENDY, VISITNUM, VISIT (visit of the dosing record) |
| DESIGN | VISITDY |

## DS (850 rows)
| Class | Variables |
|---|---|
| COLLECTED | DSTERM, DSSTDTC, DSDTC (day or minute precision), DSSPID |
| ASSIGNED | STUDYID, DOMAIN, DSCAT |
| CODED | DSDECOD (CT, mapped from DSTERM) |
| DERIVED | USUBJID, DSSEQ (= order by DSSTDTC, 100%), DSSTDY, VISITNUM, VISIT |

## SUPPDS (3 rows; IDVAR = DSSEQ)
| Class | Variables |
|---|---|
| COLLECTED | QVAL (ENTCRIT) |
| ASSIGNED | STUDYID, RDOMAIN, IDVAR, QNAM, QLABEL, QORIG |
| DERIVED | USUBJID, IDVARVAL |

## SV (3559 rows)
| Class | Variables |
|---|---|
| COLLECTED | SVSTDTC, SVENDTC |
| ASSIGNED | STUDYID, DOMAIN |
| DERIVED | USUBJID, VISITNUM, VISIT |
| DESIGN | VISITDY |
| RISK | 863 rows are unscheduled (non-integer VISITNUM); their numbering rule is sponsor-defined (S04). One VISITNUM carries two different VISIT names. |

## VS (29643 rows)
| Class | Variables |
|---|---|
| COLLECTED | VSORRES, VSORRESU, VSPOS, VSDTC, VSSTAT, VSLOC |
| ASSIGNED | STUDYID, DOMAIN, VSTESTCD, VSTEST, VSTPT, VSTPTNUM (CRF design) |
| DERIVED | USUBJID, VSSEQ (= order by VSTESTCD, VISITNUM, VSTPTNUM, 100%), VSSTRESC, VSSTRESN, VSSTRESU (H02), VSDY, VISITNUM, VISIT |
| DESIGN | VISITDY, VSELTM, VSTPTREF |
| RISK | VSBLFL follows the pilot baseline rule (C10). 8 results have no standard unit. |

## Cross-cutting gaps against SDTMIG 3.4 (for U3 / CORE)
1. **No EPOCH** in AE, EX, DS or VS. SDTMIG 3.4 expects it.
2. **No trial-design datasets** (TA, TE, TV, SE, TS) in the core set. Planned visit days and elements have no in-study source.
3. **Screen failures** are modeled as an arm (`ARMCD = Scrnfail`) rather than ARM/ARMCD null with ARMNRS (C05).
4. **MedDRA code variables** are present but entirely missing.

## Findings that affect the trap catalog (owner decisions, not applied)
- **C05:** the reference uses the 3.1.2-style screen-failure arm, so the expectation conflicts with the reference (see gap 3).
- **C13:** the ADVS reference contains `DTYPE = AVERAGE` records (admiral averages across timepoints, 20060 rows). This conflicts with C13's "no averaging".
- **C17:** ties occur naturally in clean AE data (295 groups), so a clean run already exercises it.
- **C06:** occurs naturally (ARM ≠ ACTARM for 12 subjects, counted directly).
- **S04:** occurs naturally (863 unscheduled visit rows).
