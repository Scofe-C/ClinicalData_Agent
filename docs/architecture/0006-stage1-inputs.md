# ADR 0006: Stage-1 inputs — clean ODM, CRF A/B, design tables, visibility

- Status: accepted (2026-12-11, P2)
- Context:
  - Stage 1 (`sdtm-mapper`) starts from an EDC export.
  - The experiment needs an ODM snapshot with a known correct mapping. P5 requires zero diff on it. P3 injects traps into it.
  - The generator's design is the answer key. Thus the agent's inputs must stay separate from everything judge-side. This includes metadata that would hint at the data's origin or at trap injection.

## Decision
1. **ODM reverse-generated from the reference pool** (`datagen/build_odm.py`, design `datagen/odm_design.yaml`; details in `docs/experiment/odm-design.md`).
   - **ODM 1.3.2 Snapshot, no transactions.** S01 is ENGINE_LIMIT.
   - **Only collected or coded values.** Stage 1 makes the derived variables. A missing value has no ItemData.
   - **CT submission values for categorical items.** S05 coding is a P3 trap.
   - **Horizontal VS** (one item per test per timepoint group); the agent transposes it.
   - **AE log repeat key = original entry order**, so AESEQ is reproducible.
   - **EDC unscheduled visit number item.** S04 is injected in P3.
   - **Lossless read-back with yamaa** must be 100%.
   - **Byte-deterministic output:** the process and the pool's row order do not change it.
2. **Agent-visible metadata is neutral.**
   - FileOID, study description, MetaDataVersion name and the file name (`odm/snapshot.xml`) say nothing about origin or traps.
   - P3 trap versions must use the same values.
3. **CRF A/B.**
   - Arm A gets the blank CRF, rendered from the ODM metadata only.
   - Arm B gets the aCRF: the blank CRF plus `DOMAIN.VARIABLE` per item and notes that point to rulings (D-xxx) without restating them.
   - **What the contrast measures (owner ruling P2 U3):** ItemDef names and OIDs already carry SDTM names, as a CDASH-style EDC would. The aCRF therefore adds:
     - domain placement;
     - the VS transposition key;
     - SUPP targets;
     - where the rulings apply.
   - It does not add variable names.
4. **Design tables are Parquet** (ADR 0003, owner ruling P2 U3).
   - The tables are the visit schedule, study constants, VS tests, VS timepoints and SUPP qualifiers, under `inputs/design/`, with a markdown preview.
   - **Each key must determine its columns,** or the build fails.
   - **No subject-level columns.**
   - **Joined back onto the pool, each table reproduces its variables with 0 differences.**
5. **Sponsor rulings** (`pipeline/decisions/D-001..D-013`).
   - Each ruling has five fields: id, question, ruling, who, date.
   - Evidence, trap links and deliberately unruled variables (RFSTDTC, C02) are judge-side in `datagen/decision_audit.yaml`.
   - A ruling must not take over an ASK trap's measurement point (KNOWLEDGE K50).
6. **Visibility and distribution.**
   - Everything is generated under `$REFERENCE_DIR/inputs/<variant>/`: `clean` now; `dev` and `test` (trap variants) from P3 U4.
   - Each variant is self-contained. The runner copies one variant's contents to the run's `inputs/`. The variant name never enters the run. (Amended P3 U4a.)
   - `inputs/<variant>/MANIFEST.json` (runner-only, never distributed) lists each file's sha256 and arms (A, B):

     | Visible to | Files |
     |---|---|
     | Both arms | ODM, design tables |
     | Arm A only | blank CRF |
     | Arm B only | aCRF |

   - The P4 runner copies files per arm.
   - A test scans the design, the rendered inputs and `pipeline/decisions/` for leaking words: origin, trap ids, ASK, zero-diff.
7. **Zero-diff scope and variable coverage.**
   - Every pool80 SDTM column has a basis in `datagen/variable_coverage.yaml`. The basis is one of:
     - an ODM item;
     - a ruling;
     - the SDTMIG study-day formula;
     - `unruled` (ASK);
     - `excluded`;
     - `empty`.
   - `datagen.build_inputs` fails on any gap.
   - Exclusions are only in `datagen/zero_diff_scope.yaml`: EPOCH, DM.RFPENDTC, and SUPPDM QNAM = EFFICACY.

## Reproduce
```
uv run --env-file .env python -m datagen.build_odm      # snapshot + lossless check
uv run --env-file .env python -m datagen.build_inputs   # CRF, aCRF, design tables, MANIFEST, coverage
```

## Consequences
- **P3** injects traps into a copy of this ODM.
  - The FileOID, file name and description stay identical.
  - P3 must regenerate provenance.
  - P3 first baselines the natural trap instances (C06, C17, S04, partial dates).
- **P4 runner.**
  - Distributes inputs from the MANIFEST by arm.
  - Never copies `datagen/`, the MANIFEST or provenance.
  - Feeds the zero-diff scope to `eval.diff`.
- **New rulings must be cross-checked with the trap catalog,** and must keep the five-field form.
- **Weak A/B contrast.** If the effect is too small to measure, the fallback is opaque ODM names. That needs a new ADR and a rebuild of the ODM, design and rulings.

## P2 gate (2026-12-11): passed
| Gate item | Result | Evidence |
|---|---|---|
| yamaa reads the ODM; all 80 subjects | 80 subjects, 20 scheduled events, 31 unscheduled visit instances | `datagen.build_odm` summary |
| Lossless read-back 100% | 48 variables, 31988 ItemData, 0 mismatches, 0 unclaimed, 0 uncovered | `datagen.build_odm` |
| Two builds byte-identical | ODM and inputs MANIFEST identical over 3 rebuilds in separate processes; also with reversed pool rows (test) | P2 U4; `test_bytes_do_not_depend_on_row_order` |
| Every derived variable ruled or excluded | 145 columns: 50 ODM, 76 ruling, 7 IG, 10 empty, 1 excluded, 1 unruled; 0 gaps | `datagen.build_inputs` coverage |
| Both CRF versions generated | `crf/blank.md` (A), `crf/annotated.md` (B); every item annotated | `datagen.build_inputs` |
| Design tables reproduce the pool | 0 differences on all looked-up variables | `datagen.build_inputs` reproduction |
| pytest on Windows and Docker; parity | Windows 201 passed; Linux 199 passed, 2 skipped; parity 24 results, 0 differences | P2 U4 |
| Local-path scan | 0 findings | `tools.check_no_local_paths` |
