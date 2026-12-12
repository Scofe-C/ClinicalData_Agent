# Pre-check A/B on stage 1 (dev, exploratory)

Written and committed before any run of this comparison.

## Question
Does a fixed data review listing produced before any agent (tools.precheck, no AI) do two things for the stage-1 mapper:
- help it handle trap instances, especially data-entry errors (FLAG);
- cost fewer tokens and less time?

## Design
- Variant `dev`, arm B (annotated CRF), sonnet, R1 only (`max_rounds: 1`), budget 2.0 USD per session, harness v2
  (`resume_session`), task template `task-stage1.v3.md`.
- Six domains (DM, AE, EX, DS, SV, VS). Each domain is run twice:
  - `-pc`: `precheck: true`. The runner writes `inputs/precheck/listing.md` and `listing.parquet` (pre-check 1) into the box.
  - `-nopc`: `precheck: false`. The same template; the listing paragraph is left out.
- That is the only difference within a pair. Both members of a pair are started at the same time.
- Configs: `experiments/stage1-dev-<ds>-sonnet-{pc,nopc}.yaml`.

## Measures
All are read from each run record and its R1 round.

1. **Cost:** `cost_usd`, the sum of both sessions.
2. **Wall time:** `wall_s`.
3. **Exploration:** from the session trajectory.
   - Steps in the phases profile, read-inputs, read-other and other-shell.
   - The characters those phases returned.
4. **Trap handling:** from `rounds[].instances`.
   - The share of the domain's instances with `pass` true, reported overall and by handling (FLAG, FIX, ASK, PASS).
   - `card` true: the card mentions the instance as the ledger expects.
5. **Values:** whether the run is zero-diff; the share of cells that differ, from `eval`.

## Analysis
- Results are descriptive: six pairs and one run per arm. No significance test.
- The comparison is per pair, with totals over the six pairs. A result is noted as favouring the pre-check when all of these hold:
  - more instances passed with the listing than without, summed over pairs;
  - the run with the listing cost no more than 10% above the run without it, summed.
- A change in only one domain is reported as one domain, not as an effect.

## Known limits
- The pre-check rules were written knowing the trap catalog. Its recall on dev (15 of 19 subject-level instances) is an upper bound.
- The listing also holds 67 natural findings. Most are AE ties that ruling D-007 already covers.
- Run-to-run variance of one model on one task is not measured. A difference of one instance can be noise.
- Dev only. The sealed test split is not touched.
