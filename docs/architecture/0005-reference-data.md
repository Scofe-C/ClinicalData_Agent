# ADR 0005: Reference data — source, pins, adaptation, isolation

- Status: accepted (2026-12-11, P1)
- Context: every later phase diffs against a reference. P2 reverse-generates ODM from it, P5 requires zero diff on clean data, and in P6 the judge scores against it. The reference must therefore be reproducible, versioned and conformant to the target IG wherever the owner decides. It must also stay invisible to agents.

## Decision
1. **Source and pins.**
   - Data: pharmaversesdtm **v1.5.0** + pharmaverseadam **v1.4.0**. The pair is consistent: ADaM 1.4.0 was built from SDTM 1.5.0. Both are Apache-2.0.
   - Core set: SDTM DM, SUPPDM, AE, SUPPAE, EX, DS, SUPPDS, SV, VS. ADaM ADSL, ADAE, ADVS.
   - URLs are pinned to release tags in `datagen/reference_sources.yaml`, and sha256 values in `datagen/reference_sources.lock.json`. A hash mismatch is refused, and a pinned hash is never overwritten.
2. **Faithful conversion.** `datagen/rda.py`, built on `rdata`, keeps R types and variable and dataset labels. It refuses unknown classes and non-UTC POSIXct. It runs isolated (`python -I`) on the untrusted download. pyreadr was rejected because it drops labels and mistypes all-missing character columns (KNOWLEDGE K28).
3. **Declared standards of the source:**
   - The pilot declares **SDTMIG 3.1.2** and **ADaM 2.1**, with no ADaMIG version.
   - pharmaverse states no IG version.
   - The project target stays SDTMIG 3.4 / ADaMIG 1.3. Differences were measured, not assumed (`docs/experiment/reference-gap-report.md`).
4. **Adaptation only by owner ruling.**
   - `datagen/adapt_reference.py` applies only RA01–RA03 (`docs/experiment/reference-adaptations.md`), each logged with counts.
   - Collected values are never changed.
   - Accepted gaps, such as EPOCH, are recorded as diff policy, not patched.
5. **Pool.** 80 subjects, seed 20261211, stratified by the original planned × actual arm. Datasets left empty are omitted.
6. **Isolation.**
   - Everything lives under `$REFERENCE_DIR` (`../reference`, outside the repo; a tool refuses a path inside it).
   - Agents are denied `Read(../reference/**)`. The main working session reads it only through tools that print values-free summaries; this was authorized by the owner and is enforced by leak tests.
   - Full reports, with subject-level detail, stay in `$REFERENCE_DIR/reports/`.
7. **Conformance tooling.**
   - CORE 1.0.0 runs from its pinned source archive at `$CORE_DIR` (`tools.core install`). Its rules cache is pickled, so it is trusted only through the pin.
   - Limits that the P4 eval must account for:
     - no CT value checks without Define-XML;
     - **no ADaMIG rules** in the cache;
     - EXECUTION ERRORs count as unknown, never as passed.

## Reproduce (from an empty `$REFERENCE_DIR`)
```
uv run --env-file .env python -m datagen.fetch_reference        # verifies against the lock
uv run --env-file .env python -m datagen.profile_reference > /dev/null
uv run --env-file .env python -m tools.core install
uv run --env-file .env python -m datagen.adapt_reference
```
A clean-room refetch reproduced byte-identical Parquet (P1 U1).

## Consequences
- **AESEQ.** It follows no reproducible sort rule. P2's ODM must preserve the AE source order (for example as the item-group repeat key), or AESEQ is excluded from the zero-diff target.
- **Natural traps.** The clean data already contains trap-like situations: C06, C17, S04, partial dates, and the B-category data findings. P3 must baseline them on pool80 before injecting traps (KNOWLEDGE K34, K43).
- **ADaM conventions.** The reference carries admiral template conventions, such as ADVS `DTYPE = AVERAGE`. The stage-2 SAP extract must state them (trap C13, as ruled).
- **Upgrades.** Moving to newer pharmaverse versions means changing both tags together, re-locking, re-running the profile and CORE, and re-confirming the adaptations, under a new ADR.

## P1 gate (2026-12-11): passed
| Gate item | Result | Evidence |
|---|---|---|
| `fetch_reference` reproducible from zero; hashes match | Clean-room refetch: identical source hashes and byte-identical Parquet | P1 U1 |
| pool80 manifest complete | Seed, strata, subjects, adaptation log, file hashes, diff policy | `$REFERENCE_DIR/pool80/MANIFEST.json` (judge-only) |
| Every gap-report item has a ruling | A1–A7, B, C, D, C13, AESEQ | `reference-gap-report.md` → Checkpoint rulings |
| CORE after adaptation as expected | A2 and A3 findings gone, no new findings, the same 50 execution errors | `reference-adaptations.md` → Verification |
| pytest on Windows and Docker; parity | Pass; 0 differences | PROGRESS log |
| Local-path scan | 0 findings | `tools.check_no_local_paths` |
