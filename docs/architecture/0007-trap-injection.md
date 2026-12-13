# ADR 0007: Trap injection, expected outputs, ledger and the sealed test split

- Status: accepted (2026-12-11, P3)
- Context: the experiment scores agents on pre-registered traps (`docs/experiment/trap-catalog.md`).
  - Each trap needs real instances in the agent's input.
  - Each instance needs an expected output for the judge to compare against. It must be computed before any agent runs.
  - A test split must stay unseen until the experiment ends.
  - P2 delivered one clean study build (ADR 0006). P3 turns it into trap variants.

## Decision
1. **ASK semantics (owner ruling).** An ASK item does not stop the run.
   - The agent logs it in `decisions_needed`, states the default and applies it, then continues.
   - With no default, the value stays null and is flagged.
   - Both CLAUDE.md and the catalog say so.
2. **Two disjoint pools, one study build.**
   - pool80 is the dev pool. test80 is the test pool: 80 subjects, the same arm strata, seed 20261212, disjoint from pool80.
   - Both pools share one study build: scheduled visits, CRF design, frozen ODM metadata (the union of codelists, lengths and types), and design tables.
   - The design declares valid CRF options that no subject used (study design v3: AE outcome FATAL and others, DS DEATH/OTHER, SUPPDM RACE1–5). Every variant carries them, so a trap never shows up as "value not in the codelist".
3. **Expected outputs come from a judge-side reference derivation** (`datagen/reference_derive.py`).
   - It reads only what the agent's ODM carries. The input is the yamaa read-back of the rendered file plus the design tables and the frozen codelists. It applies:
     - D-001..D-013;
     - the SDTMIG study day;
     - the reading FIXes: decoding coded values, ISO conversion of text dates, CT case;
     - the ASK defaults: C02 RFSTDTC = first dose; C03 AGE at RFSTDTC; S04 preceding scheduled VISITNUM + 0.01 × k; C17 collection order.
   - **Gate:** 0 differences from the reference on both clean pools.
   - The ground truth is the reference data. The public pilot define.xml documents only VSBLFL as ruled; AETRTEM, COMPLT* and EFFICACY are documented as "see SAP" (KNOWLEDGE K63).
4. **Classification first** (`docs/experiment/trap-instance-plan.md`). The plan puts the 38 catalog rows into these classes:

   | Class | Count | Traps |
   |---|---|---|
   | Subject injection | 19 | including NEW_FIELD H10, C04, X01, whose CRF fields are derivable from collected data (study design v2) |
   | FILE | 3 | S05, S06, S07 |
   | Natural or ruled (baselined) | 9 | |
   | SAP-level, ledgered in P4 | 4 | C10, C12, C13, C14 |
   | Deferred: needs invented data | 3 | C07, C08, C09 |
   | ENGINE_LIMIT | 1 | S01 |

   A ruling that hands the agent the answer turns a natural instance into a rule-following check. The real ASK instance is then injected where the ruling is silent: C17 on EX ties, S04 on a missing EDC visit number.
5. **Injection** (`datagen/inject_traps.py`, plan `datagen/trap_plan.yaml`).
   - **Subject traps:** one instance per variant, on one subject each, drawn with the variant seed. Exposure-chain traps avoid subjects with a natural C15 or C06.
   - **FILE traps:** one per variant. Test targets differ from dev targets (owner ruling) and are chosen from candidates with the test seed.
   - **Two ways to inject:** value traps edit a copy of the pool; ODM-level traps patch the plan and the metadata.
   - **Neutral output:** every variant renders with the frozen study metadata. Header, FileOID and file name are identical to clean.
   - **Checks enforced by the tool:**
     - cell-exact admissibility through yamaa read-back;
     - per-trap footprints restricted to the trap's subject and declared datasets;
     - FIX and PASS traps leave the expected SDTM clean;
     - no interaction (the combined footprint equals the union of single footprints).
6. **Ledger.**
   - One row per instance. It holds:
     - target edits with their true and injected values;
     - handling and review-card kind;
     - footprint cells plus probe cells (the cells a trap tests even when unchanged), each marked `exact` or `ask_default`;
     - natural instances per trap.
   - Judge-only under `$REFERENCE_DIR/ledger/`.
7. **Sealing.**
   - The test ledger is never opened before the experiment ends; tools print counts only.
   - `docs/experiment/test-ledger.lock` pre-registers it: the ledger sha256, the test ODM sha256 and every generator source hash.
   - `inject_traps --check` regenerates the test variant without writing and prints `match` or `mismatch`.
   - A change to the lock needs owner approval.

## Layout
```
$REFERENCE_DIR/inputs/{clean,dev,test}/    agent bundles (runner copies one into the run's inputs/)
$REFERENCE_DIR/expected/{dev,test}/sdtm/   expected stage-1 SDTM per variant
$REFERENCE_DIR/ledger/{dev,test}.json      ledgers (+ .sha256); test sealed
$REFERENCE_DIR/odm/metadata-study.json     frozen study build metadata
```

## Consequences
- **P4 eval.**
  - Compares agent output with `expected/<variant>`, within the zero-diff scope.
  - Scores ledger cells by kind: `exact` must match; `ask_default` must match the default **and** appear in `decisions_needed`.
  - Scores review-card entries by the instance's `review_card`.
  - R3 counterexamples come only from the dev variant.
- **P4 SAP extract.**
  - Brings the stage-2 traps C10–C14.
  - The stage-2 input is the expected trapped SDTM, never an agent's output.
  - The pilot SAP must be checked for the rules the define.xml leaves to it (D-011, D-012).
- **Changes to the study build** (design, rulings, generators) change the test ledger and need an owner-approved re-lock.
- **Fixes during P3** (all with regression tests):
  - polars group order leaked into ItemDef order (K56);
  - a rule tied on the dev pool failed on the test pool (K61);
  - the collected view read cells the ODM does not carry (K64);
  - the S04 default never ran (K67);
  - admissibility checked less than it claimed (K68).

## P3 gate (2026-12-11): passed
| Gate item | Result | Evidence |
|---|---|---|
| Every injectable trap has a dev and a test instance, or a written reason | 19 subject + 3 FILE traps per variant; natural/ruled (9) baselined; SAP-level (4) → P4; C07, C08, C09 deferred (need invented data); S01 ENGINE_LIMIT | `trap-instance-plan.md`; ledgers |
| Admissibility 100% | Every injected cell reads back exactly through yamaa (both variants) | `inject_traps` (cell-exact check, negative tests) |
| Reference derivation 0-diff on clean pools | pool80: 8 datasets, 9451 rows; test80: 8 datasets, 10041 rows; 0 differences | `reference_derive --pool` |
| Footprints and no interaction | Each trap on its own subject and declared datasets; combined footprint equals the union (dev 80 cells, test 81) | `inject_traps` |
| Variants deterministic and neutral | dev and test rebuilt twice: identical ODM and ledger hashes; header identical to clean; 0 leak words | P3 U4b |
| Test ledger sealed and pre-registered | `test-ledger.lock` committed; `--check` = match | `inject_traps --check` |
| pytest on Windows and Docker; parity; path scan | Windows 235 passed; Linux 233 passed, 2 skipped; parity 0 differences; 0 local-path findings | P3 U4b |
