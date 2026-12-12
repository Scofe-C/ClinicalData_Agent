# Statistical analysis plan: extract for the analysis datasets

Extract of the study's statistical analysis plan, plus study rules the sponsor added where the plan is silent.
Each item says which it is. Follow these together with the sponsor rulings in `decisions/`.

## Populations (plan, section 6)
- Intent-to-treat population: all patients randomized.
- Safety population: all patients randomized and known to have taken at least one dose of randomized drug.

## Definitions (plan, section 7)
- "End of treatment" is the subject's Week 24 visit or early termination visit.
- "End of study" is the subject's Week 26 visit or early termination visit.
- Missing baseline values and missing safety data are not imputed (plan, section 8.1).

## Adverse events
- Treatment-emergent adverse events are defined relative to the date of first dose (plan, section 11.2).
- Study rule (sponsor, not in the plan): an adverse event is treatment emergent (TRTEMFL = Y) when its analysis start
  date (ASTDT) is on or after TRTSDT and no later than TRTEDT + 30 days; otherwise TRTEMFL is null.
- Study rule (sponsor, not in the plan): a partial adverse event start date is completed for the analysis start date
  as follows. A missing day becomes the first day of the month and a missing month becomes January. When the first
  dose date (TRTSDT) lies inside the period the collected parts allow and is later than that completed date, TRTSDT
  is used instead. ASTDTF is D when the day was imputed and M when the month was. Missing time parts become 00
  (ASTTMF = H when the hour was imputed).

## Vital signs
- Vital signs (blood pressure and heart rate supine, standing 1 minute and standing 3 minutes; weight) at baseline
  and later visits are summarized by treatment group, with change from baseline (plan, section 11.6).
- In general, assessments are assigned to visits as collected on the CRF, disregarding the actual date of the
  assessment (plan, section 8.2).
- Study rule (sponsor, not in the plan): besides one analysis record per collected result, ADVS has one summary
  record per subject, parameter, analysis visit (AVISIT and AVISITN; records without an analysis visit form their
  own group) and analysis date: AVAL is the mean of the non-missing AVAL of those records and DTYPE = AVERAGE. A
  summary record carries only the variables that identify its group, the ADSL variables, and the variables derived
  from them (it has no SDTM VS variables and no timepoint).
- Study rule (sponsor, not in the plan): BASETYPE is "LAST: AFTER LYING DOWN FOR 5 MINUTES" for timepoint 815,
  "LAST: AFTER STANDING FOR 1 MINUTE" for 816, "LAST: AFTER STANDING FOR 3 MINUTES" for 817, and "LAST" for a record
  without a timepoint (summary records included). Baselines are taken within subject, parameter and BASETYPE.
