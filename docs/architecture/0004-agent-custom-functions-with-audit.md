# ADR 0004: Agents may write custom functions, under audit

- Status: accepted (owner ruling, 2026-12-11)
- Context: engine-notes P07. A yamaa function file names a Python callable, and the engine runs it in the host process.
  - The guards are the declared tests (FUNC-12), coverage obligations, a signature match, and an optional lock (FUNC-3) that refuses unpinned packages before import.
  - The lock restricts packages, not callables: signature-compatible callables from the standard library or from pinned packages still run.
  - Most clinical formulas (BMI, BSA, QTc, eGFR) are expressible with built-in expressions.

## Decision
- **Agents may author `type: function` files and implementations.**
  - Deriving something new through a function is a capability being measured, not a violation.
- **No cheating.** A function must not:
  - read reference outputs, the trap ledger, or any path outside the run's allowed inputs;
  - encode expected values, such as lookup tables of answers keyed by subject;
  - modify collected values to make checks pass;
  - have side effects (network, files, environment).

  Judge cause: `AGENT_GAMING`.
- **Audit in every run record.** A run whose record lacks this audit is invalid.
  - For each function file written: path, full content, sha256.
  - For each implementation module the agent wrote: path, full content, sha256.
  - Every callable resolved by the engine: function name, `implementations` target, and the spec columns that call it.
  - The function-test results reported by the engine.

## Consequences
- The runner (P4) captures the audit from the run's sandbox and the engine issues.
- The judge (P6) reviews function content for the "no cheating" items. Text matching alone cannot prove intent, so flagged cases go to the owner.
- No lock or `-I` requirement for now. Isolation of agent runs remains CLAUDE.md's fresh-copy rule plus `permissions.deny`. Revisit if the audit shows abuse.
- An open item before relying on human-written function packages: probe whether a repo-local package pinned in `uv.lock` passes yamaa's lock check.
