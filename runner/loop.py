"""The repair loop (CLAUDE.md, owner rulings P4a U5) and the run record.

Per dataset task (the domain plus its SUPP dataset), up to max_rounds rounds:
    R1 inputs only; R2 adds the knowledge layer; R3 adds counterexamples (never on the sealed test variant).
Each round: agent session -> runner runs the spec and CORE -> the agent sees those checks and revises once ->
runner runs the spec and CORE again -> the round is scored. A later round starts only if the judge does not
accept this one; the agent learns only that, plus the engine's and CORE's output.

Full artifacts (outputs, cards, transcripts, cell diffs) stay in the run directory under the runs root.
experiments/<run_id>/ gets the config and the values-free record.json.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import random
import shutil
import subprocess
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml
from jsonschema import Draft202012Validator

from eval import diff, reasons
from runner import audit, sandbox, task, trajectory
from runner.config import RunConfig, unit, variant_paths
from tools import card as cardtool
from tools.engine import engine_info

REPO = Path(__file__).resolve().parent.parent
SCHEMA = Path(__file__).with_name("record_schema.json")
EXPERIMENTS = REPO / "experiments"
COUNTEREXAMPLES = 20

CoreFn = Callable[[Path, Path], dict[str, Any]]


class RunnerError(RuntimeError):
    pass


def sha256(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


# --------------------------------------------------------------------------- judge-side services
def default_core(data_dir: Path, report: Path) -> dict[str, Any]:
    from tools import core

    return core.validate(data_dir, "sdtmig", "3-4", report)


def _reasons(output: Path, vp: Any, task_ds: list[str], sealed: bool) -> dict[str, Any]:
    """The round's difference-reason register (eval.reasons): values-free; on the sealed test variant totals only."""
    cmp = diff.compare(diff.load_dir(output), diff.load_dir(vp.expected), datasets=task_ds)
    ledger = json.loads(vp.ledger.read_text(encoding="utf-8")) if vp.ledger else None
    keys = {ds: v["key"] for ds, v in yaml.safe_load(diff.KEYS.read_text(encoding="utf-8"))["datasets"].items()}
    reg = reasons.register(cmp, ledger, ledger_keys=keys)
    return {k: reg[k] for k in ("cells_differing", "by_reason")} if sealed else reg


def _define_record(final: dict[str, Any], vp: Any, task_ds: list[str], ref: Path, sealed: bool) -> dict[str, Any]:
    """Values-free define results of a round: the in-round check (rule counts, coverage) and the judge-side agreement
    with the expected data (eval.define_agree); on the sealed test variant totals only."""
    from eval import define_agree

    d = final["define"]
    check_part = {"composed": d["composed"], "rule_status_counts": d["rule_status_counts"],
                  "findings": {i["core_id"]: i["issues"] for i in d["issues"]} if not sealed else len(d["issues"]),
                  "coverage": d["coverage"]}
    expected = {ds: df for ds, df in diff.load_dir(vp.expected).items() if ds in task_ds}
    cmp = diff.compare(expected, diff.load_dir(vp.expected), datasets=task_ds)
    pilot = next(iter(sorted((ref / "study-docs").glob("*/define.xml"))), None)
    agreement = define_agree.agree(final["output"].parent / "define.xml", expected,
                                   {ds: x.cols for ds, x in cmp.datasets.items()}, define_agree.pilot_codelist_variables(pilot))
    return {"check": check_part, "agree": {k: agreement[k] for k in ("define_present", "total", "agreement")} if not sealed
            else {"agreement": agreement["agreement"]}}


def adam_conformance(sdtm_dir: Path, adam_inputs: Path | None = None) -> CoreFn:
    """Stage 2: the ADaM conformance subset (CORE has no ADaMIG rules, K39), with the run's SDTM for DM checks and
    the input ADSL (ADAE and ADVS tasks) for the checks against ADSL."""
    from tools import adam_checks

    return lambda data_dir, report: adam_checks.validate(data_dir, report, sdtm_dir, adam_inputs)


def core_version() -> str | None:
    """The installed CORE's own version (recorded whether or not a round produced data for it)."""
    from tools import core

    try:
        core.check_installed(core.core_dir())
    except Exception:   # noqa: BLE001 - not installed or wrong version: the record says None and is invalid
        return None
    return core.CORE_VERSION


def git_info() -> dict[str, Any]:
    def git(*a: str) -> str:
        return subprocess.run(["git", *a], cwd=REPO, capture_output=True, text=True, check=True).stdout.strip()

    try:
        return {"sha": git("rev-parse", "HEAD"), "dirty": bool(git("status", "--porcelain"))}
    except (OSError, subprocess.CalledProcessError):
        return {"sha": None, "dirty": None}


def seeds(variant: str) -> tuple[int, int | None]:
    """From repo sources, never from the ledger: the pool draw seed and the trap injection seed."""
    from datagen import adapt_reference as ar

    plan = yaml.safe_load((REPO / "datagen" / "trap_plan.yaml").read_text(encoding="utf-8"))
    pool_seed = ar.TEST_SEED if variant == "test" else ar.SEED
    return pool_seed, (None if variant == "clean" else int(plan["variants"][variant]["seed"]))


# --------------------------------------------------------------------------- one authoritative check
def r2_conditions(cfg: RunConfig) -> dict[str, str]:
    """Which tasks get the knowledge layer at R2 (owner ruling P4a U7). Assigned before any round, from the seed:
    with knowledge_control, a shuffled half (rounded up) gets 'knowledge' and the rest a plain 'retry'."""
    if cfg.r2_condition:   # a one-dataset run that is part of a seeded split made outside the run
        return dict.fromkeys(cfg.datasets, cfg.r2_condition)
    if not cfg.knowledge_control:
        return dict.fromkeys(cfg.datasets, "knowledge")
    order = sorted(cfg.datasets)
    random.Random(cfg.seed).shuffle(order)
    half = (len(order) + 1) // 2
    return {ds: ("knowledge" if i < half else "retry") for i, ds in enumerate(order)}


DEFINE_CREATED = "2026-01-01T00:00:00"   # fixed creation time: the composed define.xml is reproducible


def _define_path(project: Path) -> Path | None:
    """Where the project's adam section publishes define.xml (relative to the project file)."""
    try:
        doc = yaml.safe_load(project.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError, UnicodeDecodeError):
        return None
    target = ((doc.get("adam") or {}) if isinstance(doc, dict) else {}).get("define")
    return (project.parent / target) if isinstance(target, str) else None


def check(b: sandbox.Box, dataset: str, datasets: list[str], where: Path, core_fn: CoreFn,
          define: bool = False) -> dict[str, Any]:
    """Run the agent's spec (or project) as the runner, snapshot the task's outputs, run CORE on them. With DEFINE
    (stage 2), also compose the project's define.xml and add the define-vs-data findings to the conformance summary."""
    where.mkdir(parents=True, exist_ok=True)
    target = "specs/project.yaml" if (b.box / "specs" / "project.yaml").is_file() else f"specs/{dataset}.yaml"
    for p in (b.box / "output").glob("*.parquet"):
        p.unlink()
    if not (b.box / target).is_file():
        engine = {"status": "missing", "error": f"no spec at {target}", "issues": []}
    else:
        _, engine, err = sandbox.run_tool(b, "engine", "run", target, "--save")
        engine = engine or {"status": "error", "error": "the engine produced no result", "issues": []}
        if "guard_blocked" in err:
            engine["guard_blocked"] = True
    out = where / "output"
    out.mkdir(exist_ok=True)
    for ds in datasets:
        src = b.box / "output" / f"{ds}.parquet"
        if src.is_file():
            shutil.copy2(src, out / src.name)
    core_summary, core_error = None, None
    if any(out.glob("*.parquet")):
        try:
            core_summary = core_fn(out, where / "core-report.json")
        except Exception as exc:   # noqa: BLE001 - recorded; a run without CORE is invalid
            core_error = f"{type(exc).__name__}: {exc}"
    define_summary = None
    if define:
        define_summary = _define_round(b, where, out, datasets)
        if core_summary is not None:   # the agent sees define findings with the ADaM checks
            core_summary = core_summary | {"issues": [*core_summary.get("issues", []), *define_summary["issues"]]}
    cards = where / "cards"
    for ds in datasets:
        src = b.box / "cards" / ds
        if src.is_dir():
            shutil.copytree(src, cards / ds, dirs_exist_ok=True)
    return {"engine": engine, "core": core_summary, "core_error": core_error, "output": out, "cards": cards, "target": target,
            "define": define_summary}


def _define_round(b: sandbox.Box, where: Path, out: Path, datasets: list[str]) -> dict[str, Any]:
    """Compose the agent's define.xml (as the runner, like the engine run) and check it against the round's data."""
    from tools import define_check

    project = b.box / "specs" / "project.yaml"
    composed = None
    if project.is_file() and (target := _define_path(project)) is not None:
        target.unlink(missing_ok=True)
        _, res, _ = sandbox.run_tool(b, "engine", "submission", "specs/project.yaml", "--section", "adam",
                                     "--created", DEFINE_CREATED)
        if target.is_file() and (res or {}).get("status") == "succeeded":
            composed = where / "define.xml"
            shutil.copy2(target, composed)
    return define_check.validate(composed, out, where / "define-report.json", datasets) | {"composed": composed is not None}


def card_status(cards: Path, dataset: str) -> str:
    p = cards / dataset / "step.json"
    if not p.is_file():
        return "missing"
    c, errors = cardtool.load(p)
    return "valid" if not (errors or cardtool.validate(c)) else "invalid"


def _engine_summary(e: dict[str, Any]) -> dict[str, Any]:
    sev: dict[str, int] = {}
    for i in e.get("issues") or []:
        sev[i.get("severity", "?")] = sev.get(i.get("severity", "?"), 0) + 1
    return {"status": e.get("status"), "issues_by_severity": dict(sorted(sev.items())), "guard_blocked": bool(e.get("guard_blocked"))}


def _core_summary(c: dict[str, Any] | None, err: str | None) -> dict[str, Any]:
    if c is None:
        return {"ran": False, "error": err}
    return {"ran": True, "version": c.get("engine"), "rule_status_counts": c.get("rule_status_counts"),
            "findings": sorted({i["core_id"] for i in c.get("issues") or []}), "error": err}


def _session(turn_text: str, box: Path) -> dict[str, Any]:
    s = audit.scan_transcript(turn_text, box)
    return {k: s[k] for k in ("tool_calls", "tools", "models", "tokens", "cost_usd", "turns", "is_error", "has_result",
                              "ended", "terminal_reason", "api_error")} | {
        "permission_denials": len(s["permission_denials"]), "findings": len(s["findings"]),
        "harness_reads": len(s["harness_reads"])}


# --------------------------------------------------------------------------- the run
def run(cfg: RunConfig, agent: Any, ref: Path, *, runs_root: Path | None = None, experiments: Path = EXPERIMENTS,
        core_fn: CoreFn = default_core, git_fn: Callable[[], dict[str, Any]] = git_info, allow_test: bool = False,
        knowledge_source: Path = sandbox.EXCERPTS, lookup_agent: Any = None,
        core_version_fn: Callable[[], str | None] = core_version, adam_fn: CoreFn | None = None) -> dict[str, Any]:
    if cfg.variant == "test" and not allow_test:
        raise RunnerError("the test variant is sealed until the experiment ends")
    vp = variant_paths(ref, cfg.variant, cfg.stage)
    if not (vp.inputs / "MANIFEST.json").is_file() or not vp.expected.is_dir():
        raise RunnerError(f"the {cfg.variant} inputs or expected data are missing")
    sealed = cfg.variant == "test"
    started = dt.datetime.now(dt.timezone.utc)
    t0 = time.monotonic()
    run_id = f"{started:%Y%m%d-%H%M%S}-{cfg.name}-{uuid.uuid4().hex[:6]}"
    root = runs_root or sandbox.runs_root()
    b = sandbox.build(vp.inputs, cfg.arm, uuid.uuid4().hex[:12], root, datasets=list(cfg.datasets))
    precheck_info = sandbox.add_precheck(b) if cfg.precheck else None
    conformance = "CORE"
    if cfg.stage == 2:   # the ADaM checks replace CORE in the round (owner decision, P4b)
        from tools import adam_checks

        core_fn = adam_fn or adam_conformance(b.box / "inputs" / "sdtm", b.box / "inputs" / "adam")
        core_version_fn = lambda: adam_checks.VERSION   # noqa: E731
        conformance = "ADaM checks"
    judge = b.run_dir / "judge"
    template = REPO / cfg.task_template
    system_prompt = REPO / cfg.agent_prompt if cfg.agent_prompt else None
    lookup_prompt = REPO / cfg.lookup_prompt if cfg.lookup_prompt else None
    if (lookup_agent is None) != (lookup_prompt is None):
        raise RunnerError("a lookup session needs both lookup_prompt in the config and a lookup agent")
    expected_names = {p.stem.lower() for p in vp.expected.glob("*.parquet")}
    max_rounds = min(cfg.max_rounds, 2) if sealed else cfg.max_rounds     # R3 never runs on the sealed test variant

    sessions, rounds, transcripts, engines = [], [], [], []
    knowledge_by_round: dict[str, str] = {}
    results: dict[str, Any] = {}
    conditions = r2_conditions(cfg)
    for ds in cfg.datasets:
        sandbox.disable_knowledge(b)          # every task starts without the knowledge layer
        task_ds = unit(ds, expected_names, cfg.stage)
        previous: tuple[dict | None, dict | None] | None = None
        examples: list[dict[str, Any]] | None = None
        passed = False
        stopped: str | None = None
        for r in range(1, max_rounds + 1):
            if r == 2 and conditions[ds] == "knowledge" and not b.knowledge:
                sandbox.enable_knowledge(b, knowledge_source)
            if r == 3:
                if sealed:
                    raise RunnerError("R3 counterexamples are never given on the test variant")
                cmp = diff.compare(diff.load_dir(judge / ds / f"R{r - 1}" / "final" / "output"), diff.load_dir(vp.expected),
                                   datasets=task_ds)
                examples = diff.counterexamples(cmp, COUNTEREXAMPLES)
            knowledge_by_round[f"{ds}:R{r}"] = sandbox.knowledge_hash(b) if b.knowledge else "none"
            rdir = judge / ds / f"R{r}"
            round_sessions = []
            if r == 2 and lookup_agent is not None and conditions[ds] == "knowledge":   # lookup opens the knowledge round
                prompt = task.lookup(ds)
                turn = lookup_agent.run(b, prompt)
                transcripts.append(turn.transcript)
                rdir.mkdir(parents=True, exist_ok=True)
                (rdir / "lookup.jsonl").write_text(audit.scrub_transcript(turn.transcript, b.box), encoding="utf-8")
                sessions.append({"dataset": ds, "round": r, "session": 0, "role": "lookup", "sha256": sha256(prompt.encode("utf-8"))})
                round_sessions.append(_session(turn.transcript, b.box) | {"role": "lookup", "wall_s": round(turn.wall_s, 1),
                                                                         "returncode": turn.returncode,
                                                                         "notes_written": (b.box / "knowledge" / "notes" / f"{ds}.md").is_file()})
            sid = str(uuid.uuid4()) if cfg.resume_session else None
            done: list[str] = []          # this round's mapper transcripts, for per-session usage deltas
            for s, checks in ((1, None), (2, "checks")):
                if checks:
                    first = check(b, ds, task_ds, rdir / "checks", core_fn, cfg.define)
                    engines.append(first["engine"])
                    checks_arg = (first["engine"], first["core"])
                else:
                    checks_arg = None
                prompt = task.compose(ds, r, max_rounds, knowledge=b.knowledge, checks=checks_arg, previous=previous,
                                      counterexamples=examples if r == 3 else None, template=template,
                                      conformance=conformance, precheck=cfg.precheck)
                turn = agent.run(b, prompt, session_id=sid, resume=sid is not None and s == 2)
                transcripts.append(turn.transcript)
                (rdir).mkdir(parents=True, exist_ok=True)
                st = trajectory.steps(turn.transcript)
                (rdir / f"session{s}.trajectory.md").write_text(trajectory.markdown(f"{ds} R{r} session {s}", st),
                                                                  encoding="utf-8", newline="\n")
                (rdir / f"session{s}.jsonl").write_text(audit.scrub_transcript(turn.transcript, b.box), encoding="utf-8")
                sessions.append({"dataset": ds, "round": r, "session": s, "role": "mapper", "sha256": sha256(prompt.encode("utf-8"))})
                before_tok, before_cost, _ = usage_totals(done)
                done.append(turn.transcript)
                after_tok, after_cost, _ = usage_totals(done)
                delta = {"tokens": {k: after_tok[k] - before_tok[k] for k in after_tok},
                         "cost_usd": round(after_cost - before_cost, 6)}
                round_sessions.append(_session(turn.transcript, b.box) | delta | {"role": "mapper", "trajectory": trajectory.summary(st),
                                                                         "resumed": sid is not None and s == 2,
                                                                         "wall_s": round(turn.wall_s, 1),
                                                                         "returncode": turn.returncode})
            final = check(b, ds, task_ds, rdir / "final", core_fn, cfg.define)
            engines.append(final["engine"])
            ev = diff.evaluate(final["output"], vp.expected, vp.ledger, final["cards"],
                               None if sealed else rdir / "eval", allow_test=sealed, datasets=task_ds)
            if sealed:   # counts only: no instance list, no column names
                ev = {k: ev[k] for k in ("task", "sealed", "zero_diff", "ledger") if k in ev} | {
                    "datasets": {d: {k: v for k, v in s.items() if isinstance(v, int) and not isinstance(v, bool) or v is None}
                                 for d, s in ev["datasets"].items()}}
            cards = {d: card_status(final["cards"], d) for d in [ds]}
            led = ev.get("ledger")
            ledger_ok = led is None or led["pass"] == led["instances"]
            passed = bool(ev["zero_diff"]) and all(v == "valid" for v in cards.values()) and ledger_ok
            rounds.append({"dataset": ds, "round": r, "datasets": task_ds, "knowledge": knowledge_by_round[f"{ds}:R{r}"],
                           "counterexamples_given": len(examples or []) if r == 3 else 0, "sessions": round_sessions,
                           "engine": _engine_summary(final["engine"]), "core": _core_summary(final["core"], final["core_error"]),
                           "cards": cards, "eval": {k: v for k, v in ev.items() if k != "instances"},
                           "instances": [{k: i[k] for k in ("trap_id", "handling", "value_ok", "card", "pass")}
                                         for i in ev.get("instances", []) if i.get("attempted", True)],
                           "reasons": _reasons(final["output"], vp, task_ds, sealed),
                           **({"define": _define_record(final, vp, task_ds, ref, sealed)} if cfg.define else {}),
                           "accepted": passed})
            if passed:
                break
            if ev["zero_diff"]:
                # every value is right and only the card (or the card part of a trap) fails: a later round could tell
                # the agent nothing it can act on, so the task ends here (owner ruling 2026-12-12, P4b U6)
                stopped = "values_correct_card_failed"
                break
            previous = (final["engine"], final["core"])
        results[ds] = {"accepted": passed, "rounds_used": r, "r2_condition": conditions[ds]} | (
            {"stopped": stopped} if stopped else {})

    removed = [a.cleanup(b.box) for a in (agent, lookup_agent) if a is not None and hasattr(a, "cleanup")]
    fa = audit.function_audit(b.box)
    sa = audit.spec_audit(b.box, engines)
    log = sandbox.tool_log(b)
    joined = "\n".join(transcripts)
    ta = audit.scan_transcript(joined, b.box)
    tokens, cost, models = usage_totals(transcripts)
    core_versions = sorted({r["core"].get("version") for r in rounds if r["core"].get("ran") and r["core"].get("version")})
    pool_seed, injection_seed = seeds(cfg.variant)
    installed_core = core_version_fn()
    if installed_core is not None and any(v != installed_core for v in core_versions):
        installed_core = None   # a round reported another CORE version: invalid
    record = {
        "schema_version": 1, "run_id": run_id, "config": cfg.as_dict(),
        "started_at": started.isoformat(timespec="seconds"),
        "ended_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "wall_s": round(time.monotonic() - t0, 1),
        "git": git_fn(), "models": sorted(models),
        "prompts": {"template_sha256": sha256(template.read_bytes()),
                    "system_prompt_sha256": sha256(system_prompt.read_bytes()) if system_prompt else None,
                    "lookup_prompt_sha256": sha256(lookup_prompt.read_bytes()) if lookup_prompt else None, "sessions": sessions},
        "engine": engine_info(), "core": {"version": installed_core, "versions_seen": core_versions},
        "data": {"variant": cfg.variant, "arm": cfg.arm, "pool": vp.pool, "pool_seed": pool_seed, "injection_seed": injection_seed,
                 "inputs_manifest_sha256": sha256((vp.inputs / "MANIFEST.json").read_bytes()),
                 "precheck": precheck_info},
        "knowledge": {"by_round": knowledge_by_round},
        "tokens": tokens, "cost_usd": round(cost, 6),
        "box": {"files_sha256": sha256(json.dumps(b.files, sort_keys=True).encode()),
                "tools_sha256": sha256(json.dumps(b.tools_sha, sort_keys=True).encode()), "tools_changed": sandbox.changed_tools(b),
                "persisted_sessions_removed": sum(removed), "run_dir": b.run_dir.name},
        "function_audit": {"function_files": [{k: f[k] for k in ("path", "name", "implementations", "sha256")} for f in fa["function_files"]],
                           "modules": [{k: m[k] for k in ("path", "sha256", "flags")} for m in fa["modules"]],
                           "callables": sa["callables"], "function_tests": sa["function_tests"], "spec_inputs": sa["spec_inputs"],
                           "intermediate_inputs": sa["intermediate_inputs"],
                           "flagged": {"modules": fa["flagged_modules"], "inputs_outside_inputs_dir": sa["inputs_outside_inputs_dir"],
                                       "unknown_functions_called": sa["unknown_functions_called"]}},
        "tool_log": {"calls": len(log), "by_caller": {c: sum(e["caller"] == c for e in log) for c in ("agent", "runner")},
                     "refused": [e.get("refused") for e in log if e.get("refused")],
                     "guard_blocked": sorted({g for e in log for g in e.get("guard_blocked", [])})},
        "transcript_audit": {"findings": ta["findings"], "permission_denials": ta["permission_denials"],
                             "harness_reads": ta["harness_reads"]},
        "rounds": rounds, "result": {"datasets": results,
                                     "sessions_out_of_budget": sum(s.get("ended") == "error_max_budget_usd"
                                                                   for r in rounds for s in r["sessions"])},
    }
    record["invalid_reasons"] = validate(record)
    record["valid"] = not record["invalid_reasons"]
    # full artifacts (function and module contents, record) beside the box; values-free record in the repo
    (b.run_dir / "function-audit.json").write_text(json.dumps(fa, indent=1, ensure_ascii=False), encoding="utf-8")
    (b.run_dir / "record.json").write_text(json.dumps(record, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    exp = experiments / run_id
    exp.mkdir(parents=True)
    (exp / "config.yaml").write_text(yaml.safe_dump(cfg.as_dict(), sort_keys=False), encoding="utf-8", newline="\n")
    (exp / "record.json").write_text(json.dumps(record, indent=1, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    (exp / "run-location.txt").write_text(f"full artifacts: <runs root>/{b.run_dir.name}\n", encoding="utf-8", newline="\n")
    return record


USAGE_KEYS = {"input": "inputTokens", "output": "outputTokens", "cache_creation": "cacheCreationInputTokens",
              "cache_read": "cacheReadInputTokens"}


def usage_totals(transcripts: list[str]) -> tuple[dict[str, int], float, set[str]]:
    """Sum usage over sessions. A result event reports the whole session so far, and a resumed session
    reports again from its start (verified P4a U6), so only the increase since the session's last result counts."""
    tokens = dict.fromkeys(USAGE_KEYS, 0)
    cost, models = 0.0, set()
    last: dict[str, dict[str, float]] = {}
    for t in transcripts:
        for e in audit.events(t):
            if e.get("type") != "result":
                continue
            sid = e.get("session_id") or f"anon-{len(last)}-{id(e)}"
            prev = last.get(sid, {})
            now = {"cost": float(e.get("total_cost_usd") or 0)}
            for m, u in (e.get("modelUsage") or {}).items():
                models.add(m)
                for k, src in USAGE_KEYS.items():
                    now[f"{m}:{k}"] = now.get(f"{m}:{k}", 0) + int(u.get(src) or 0)
            cost += now["cost"] - prev.get("cost", 0.0)
            for key, v in now.items():
                if key != "cost":
                    tokens[key.split(":", 1)[1]] += int(v - prev.get(key, 0))
            last[sid] = now
    return tokens, cost, models


def validate(record: dict[str, Any]) -> list[str]:
    """Why a record is invalid (empty = valid): its schema plus the CLAUDE.md fields that must be present."""
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    reasons = [f"{'/'.join(map(str, e.absolute_path)) or '(record)'}: {e.message}"
               for e in sorted(Draft202012Validator(schema).iter_errors(record), key=lambda e: list(map(str, e.absolute_path)))]
    for r in record.get("rounds", []):
        for s in r.get("sessions", []):
            if not s.get("has_result"):
                reasons.append(f"{r['dataset']} R{r['round']}: an agent session ended without a result event")
            if s.get("api_error"):   # P4b U7d: a usage limit cut two ADVS rounds short; such a round measures nothing
                reasons.append(f"{r['dataset']} R{r['round']}: an agent session was ended by the service ({s['api_error']})")
    findings = (record.get("transcript_audit") or {}).get("findings") or []
    if findings:   # a tool call aimed outside the box or at judge-side names: the judge reviews it before the run counts
        reasons.append(f"transcript audit: {len(findings)} finding(s) for judge review")
    return reasons
