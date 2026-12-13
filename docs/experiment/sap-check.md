# Pilot SAP and ADaM define check (P4b U1)

Conclusion: the pilot SAP exists (CSR Appendix 9).
- It decides C11 and C16 in principle.
- It is silent on C10 (vital signs), C13 and C14.
- On partial AE dates, it disagrees with the pilot's own ADaM define and program.
- Six items need an owner ruling before anyone writes the SAP extract.

## Sources
All files come from the public CDISC pilot repository (`cdisc-org/sdtm-adam-pilot-project`, branch `master`, `updated-pilot-submission-package/900172/m5/`).
- Downloaded 2026-12-12 and treated as untrusted input.
- Parsed with `python -I`. define.xml read with entity resolution and network access off.

| File | Path in the package | sha256 |
|---|---|---|
| CSR (SAP = Appendix 9, PDF pages 416–487) | `53-clin-stud-rep/.../cdiscpilot01/cdiscpilot01.pdf` | `0cab016c76abb3dcaef31110611c95dbd9cd00df083b35e6d28fd69fca0d842d` |
| ADaM define.xml (define 1.0, derivations in `Comment`) | `datasets/cdiscpilot01/analysis/adam/datasets/define.xml` | `7e6d580e0839564f6f119c4ba7e15963d3cf7cd0c88e9f3d7da5ad396221b1cd` |
| ADaM data guide (ADRG) | `datasets/cdiscpilot01/analysis/adam/datasets/dataguide.pdf` | `045d5c2cfd72d0fc147e84c1498aec7d6e52a7a6cf48e42ede77dc26d0122edc` |
| ADAE program | `datasets/cdiscpilot01/analysis/adam/programs/adae.sas` | `bf752a85bb3301a290b72d1bff18a4d47309bb23d9a9eb3dede84d2b5be87287` |

These files are the target study's own specification. They are judge-side only and never go to an agent (CLAUDE.md "Do Not"). An agent sees only the SAP extract that the owner approves.

The pharmaverse reference ADaM is not the pilot ADaM. The admiral templates made it from the pilot SDTM (K63). Where the pilot documents and admiral differ, the reference data still decides the expected output. The exception: the owner adapts the reference (as with A1–A3, ADR 0005).

## Findings

| Topic | SAP (CSR page) | Pilot define / program | Catalog / ruling today | Agreement |
|---|---|---|---|---|
| TEAE | §11.2 (p431): start date on or after the first-dose date | `TRTEMFL = Y if ASTDT >= TRTSDT` | D-011 (stage 1) | agree |
| Partial AE start date (C11) | §11.2 (p431): "treatment emergent if the year and/or the month is the same as the treatment start year and month"; no imputation when the partial date is clearly before treatment | ASTDT: missing day → `01`; month missing → no imputation; `ASTDTF = D` (adae.sas lines 28–30) | D-011: partial date in the first-dose month = N. Catalog C11: admiral rule (day → 1st, but not before TRTSDT) | **conflict:** SAP says Y for the first-dose month; define, program and D-011 say N; admiral says Y |
| Multiple VS measurements (C13) | §11.6 (p432): summarized by position and timepoint (supine, standing 1 and 3 min). No averaging rule | ADVS has no DTYPE; only the QS datasets have DTYPE (LOCF) | Gap report: "the SAP extract states the averaging rule"; reference ADVS has `DTYPE = AVERAGE` (admiral) | **conflict:** the SAP is silent, so by the catalog's own wording C13 is ASK, not FIX |
| VS baseline (C10) | §9.2 (p428): weight at Visit 3, height at Visit 1. Nothing else for vital signs | `BASE = VSSTRESN where VSBLFL = "Y"` | D-010: VSBLFL at visit BASELINE. C10: ASK (owner: not in the extract) | consistent; C10 stays ASK |
| CHG at baseline (C14) | not stated | `CHG = AVAL - BASE` on every record (so 0 on the baseline record) | C14: ASK, default null (owner: not in the extract) | **conflict with the default:** the pilot gives 0; unknown if the reference gives 0 or null (U2) |
| Visit windows (C12) | §8.2 (p426): visits as collected on the CRF; windows only for ADAS-Cog, CIBIC+, NPI-X and labs | AVISIT from VS.VISIT; missing for screening, unscheduled and event visits | C12: ASK | consistent: no windows for VS in this study |
| TRTEDT (C15) | §8.1 (p425): missing safety data are not imputed | TRTEDT = last EXENDTC; **if missing and the subject discontinued after visit 3, use the discontinuation date** | C15 stage 2: ASK, do not impute | **conflict:** the pilot define imputes; the SAP's "not imputed" applies to safety data |
| Safety population (C16) | §6 (p424): randomized and known to have taken at least one dose | `SAFFL = Y if ITTFL = Y and TRTSDT not missing`, with TRTSDT = **SV date of visit 3** (not EX) | C16: ≥ 1 dose | same intent, different source variable; agrees only if visit 3 ⇔ dosed |
| Planned vs actual treatment (C06) | — | `TRT01A = TRT01P` ("no difference between actual and randomized treatment") | C06: TRT01A from ACTARM; pool80 has subjects with ARM ≠ ACTARM (K34) | **conflict:** check in U2 which one the reference follows |
| Completers | §6 (p424): completed the Week 24 visit (Visit 12) | `COMP24FL = Y if SV.VISITNUM = 12 and ENDDT >= that date` | D-012 (stage 1) | agree |

## What this means for the SAP extract
- The extract can quote only rules that the SAP actually states. The SAP states TEAE, populations and completers. Its wording on partial dates conflicts with the study's own program.
- C13 cannot be FIX "because the SAP says so", because the SAP is silent. There are two options:
  - The owner writes the averaging rule into the extract as a study rule. C13 then measures how the agent follows an instruction.
  - C13 becomes ASK, and an adaptation removes the reference's `DTYPE = AVERAGE` records.
- U2 checks the values that the reference data will settle (C06, C14, C15, C16), with the "tool reads, returns counts only" pattern.

## Owner rulings (2026-12-12)
- **C13:** the averaging rule goes into the SAP extract as an owner-written study rule, marked as not from the original SAP. C13 stays FIX. The reference ADVS (`DTYPE = AVERAGE`) does not change.
- **C11:** the extract states the rule that the reference ADAE actually follows (U2 counts it, judge-side), with `ASTDTF = D`. It does not quote the SAP sentence.
- **Storage:** the four documents are under `$REFERENCE_DIR/study-docs/<commit>/`. `datagen.fetch_study_docs` fetches and hash-locks them (`datagen/study_docs_sources.yaml`, `.lock.json`).
