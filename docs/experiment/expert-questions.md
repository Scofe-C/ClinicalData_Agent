# Questions for clinical programming experts (P4b, 2026-12-12)

Context: an experiment platform where agents write derivation specs for ODM → SDTM → ADaM on the CDISC pilot
study (pharmaverse data; ADaM reference built by the admiral 1.5 templates). Each question names what we do now
and why the answer matters. No subject data is included.

## A. Collected data (SDTM layer)

1. **Entry errors that reach analysis.** An AE whose collected end date is 3 days before its start date; a baseline
   weight of 98 LB among later weights of 170–180 LB. We keep them as collected and flag them in the review card.
   - In practice, is the analysis dataset derived from them as they are (negative duration, a baseline that drives
     every later change), or is derivation held until the data query is answered?
2. **Partial dates.** AE start: missing day → first of the month, but the first-dose date when that is later and inside
   the collected month; missing month → January. AE end: last day of the month / December, capped at the death or
   end-of-study date when that date is inside the collected period. Always with an imputation flag.
   - Are these the usual sponsor conventions? Is the cap at death / end of study common?
3. **Last dose without an end date** (early discontinuation). SDTM RFXENDTC takes the latest collected end date, which
   is an earlier dosing period's. In ADaM we leave the question open (ASK).
   - What is the usual rule for TRTEDT here: last dose start date, discontinuation date, or missing? How does it
     affect the treatment-emergent window and on-treatment flags?
4. **Records with a date but no time on the first-dose day** (vital signs at the Baseline visit).
   - Are they treated as pre-dose (baseline-eligible)? Is the implicit midnight a known issue reviewers raise?
5. **Visits not assigned by date.** Screening, unscheduled and retrieval visits get no analysis visit (as collected,
   plan section 8.2); no windows are built.
   - Is "as collected, no windows" acceptable for a pivotal study, or are windows expected?
6. **Treatment-emergent flag at two levels.** SDTM (SUPPAE.AETRTEM, our stage-1 rule) and ADaM (TRTEMFL, admiral rule)
   disagree for an AE with a partial start date in the first-dose month.
   - Is it normal that they differ? Which one do reviewers expect to match the tables?

## B. Derivation conventions (spec layer)

7. **Baseline (ABLFL / BASE)** — the largest single source of disagreement in our runs. Two agents chose different,
   reasonable rules and lost thousands of cells:
   - by date (last non-missing value on or before first dose, whatever the visit) or by the Baseline visit?
   - from collected records only, or may a derived summary (average) record be the baseline?
   - a group with no collected baseline (e.g. a timepoint-free "LAST" baseline for blood pressure): BASE missing, or
     fall back to another record?
   - tie order for same-day records (visit number, sequence number)?
   Which of these does a SAP normally state, and which are left to programming conventions?
8. **Change from baseline on the baseline record itself:** missing or 0? (ADaMIG 3.3.4 says producer choice.)
9. **Average records (DTYPE = AVERAGE).** One per subject, parameter, analysis visit and date; records without an
   analysis visit (screening and unscheduled on the same day) are averaged together, and parameters measured once
   per visit (weight) also get one.
   - Is averaging across different unscheduled visits on one day acceptable? Are single-record averages normal?
10. **Duration with a negative difference.** We wrote "ADURN = AENDT − ASTDT + 1 when not negative"; both agents read
    it as "missing when negative", the reference gives the plain negative difference.
    - What is the usual rule, and how is it worded in a derivation spec so it cannot be misread?
11. **Numeric precision.** Mathematically equal formulas differ in the last binary digit (about 26% of percent-change
    values). We compare derived numbers at 12 significant digits.
    - How do validation teams compare derived numerics in double programming (tolerance, rounding, exact)?
12. **ADSL as an input.** BDS and OCCDS datasets take subject-level variables from the final ADSL. Is that the normal
    dependency, and are ADSL variables re-checked in each BDS dataset?

## C. Rules and governance

13. **Conflicting sources.** The pilot SAP, the ADaM define.xml and the programs disagree in places; the delivered data
    follows the programs. When documents and programs disagree, which governs, and how is it resolved?
14. **Writing derivation rules.** Our rulings are prose (see question 10). Is there a standard form (pseudo-code in
    define.xml / ADRG, a data handling plan, a derivation spec template) that removes ambiguity?
15. **Study-level ambiguities.** Some open questions affect every subject (baseline definition, change at baseline).
    Where does a sponsor record such decisions (SAP amendment, data handling plan, programming notes)?
16. **What we left out.** Derived parameters (MAP, BMI, BSA), end-of-treatment records, normal ranges and reference-range
    flags are outside our comparison. In real studies, how much of the programming error is in these?
17. **Conformance checks.** CORE 1.0.0 has no ADaM rules; we use a hand-written subset of ADaM CR v5.0 (39 rules).
    What do teams use in practice (e.g. Pinnacle 21 Enterprise), and which checks catch real errors most often?
18. **Validation practice.** We score against one reference derivation plus a trap ledger. Is independent double
    programming still the norm, and what disagreement rate between two programmers is considered normal?
