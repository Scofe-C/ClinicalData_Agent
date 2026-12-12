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
