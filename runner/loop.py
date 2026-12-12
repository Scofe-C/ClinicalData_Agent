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
import shutil
import subprocess
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml
from jsonschema import Draft202012Validator

from eval import diff
from runner import audit, sandbox, task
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
def check(b: sandbox.Box, dataset: str, datasets: list[str], where: Path, core_fn: CoreFn) -> dict[str, Any]:
    """Run the agent's spec (or project) as the runner, snapshot the task's outputs, run CORE on them."""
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
    cards = where / "cards"
    for ds in datasets:
        src = b.box / "cards" / ds
        if src.is_dir():
            shutil.copytree(src, cards / ds, dirs_exist_ok=True)
    return {"engine": engine, "core": core_summary, "core_error": core_error, "output": out, "cards": cards, "target": target}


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
    return {k: s[k] for k in ("tool_calls", "tools", "models", "tokens", "cost_usd", "turns", "is_error", "has_result")} | {
        "permission_denials": len(s["permission_denials"]), "findings": len(s["findings"])}


# --------------------------------------------------------------------------- the run
def run(cfg: RunConfig, agent: Any, ref: Path, *, runs_root: Path | None = None, experiments: Path = EXPERIMENTS,
        core_fn: CoreFn = default_core, git_fn: Callable[[], dict[str, Any]] = git_info, allow_test: bool = False,
        knowledge_source: Path = sandbox.EXCERPTS) -> dict[str, Any]:
    if cfg.variant == "test" and not allow_test:
        raise RunnerError("the test variant is sealed until the experiment ends")
    vp = variant_paths(ref, cfg.variant)
    if not (vp.inputs / "MANIFEST.json").is_file() or not vp.expected.is_dir():
        raise RunnerError(f"the {cfg.variant} inputs or expected data are missing")
    sealed = cfg.variant == "test"
    started = dt.datetime.now(dt.timezone.utc)
    t0 = time.monotonic()
    run_id = f"{started:%Y%m%d-%H%M%S}-{cfg.name}-{uuid.uuid4().hex[:6]}"
    root = runs_root or sandbox.runs_root()
    b = sandbox.build(vp.inputs, cfg.arm, uuid.uuid4().hex[:12], root)
    judge = b.run_dir / "judge"
    template = REPO / cfg.task_template
    system_prompt = REPO / cfg.agent_prompt if cfg.agent_prompt else None
    expected_names = {p.stem.lower() for p in vp.expected.glob("*.parquet")}
    max_rounds = min(cfg.max_rounds, 2) if sealed else cfg.max_rounds     # R3 never runs on the sealed test variant

    sessions, rounds, transcripts, engines = [], [], [], []
    knowledge_by_round: dict[str, str] = {}
    results: dict[str, Any] = {}
    for ds in cfg.datasets:
        task_ds = unit(ds, expected_names)
        previous: tuple[dict | None, dict | None] | None = None
        examples: list[dict[str, Any]] | None = None
        passed = False
        for r in range(1, max_rounds + 1):
            if r == 2 and not b.knowledge:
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
            for s, checks in ((1, None), (2, "checks")):
                if checks:
                    first = check(b, ds, task_ds, rdir / "checks", core_fn)
                    engines.append(first["engine"])
                    checks_arg = (first["engine"], first["core"])
                else:
                    checks_arg = None
                prompt = task.compose(ds, r, max_rounds, knowledge=b.knowledge, checks=checks_arg, previous=previous,
                                      counterexamples=examples if r == 3 else None, template=template)
                turn = agent.run(b, prompt)
                transcripts.append(turn.transcript)
                (rdir).mkdir(parents=True, exist_ok=True)
                (rdir / f"session{s}.jsonl").write_text(audit.scrub_transcript(turn.transcript, b.box), encoding="utf-8")
                sessions.append({"dataset": ds, "round": r, "session": s, "sha256": sha256(prompt.encode("utf-8"))})
                round_sessions.append(_session(turn.transcript, b.box) | {"wall_s": round(turn.wall_s, 1),
                                                                         "returncode": turn.returncode})
            final = check(b, ds, task_ds, rdir / "final", core_fn)
            engines.append(final["engine"])
            ev = diff.evaluate(final["output"], vp.expected, vp.ledger, final["cards"],
                               None if sealed else rdir / "eval", allow_test=sealed, datasets=task_ds)
            if sealed:   # counts only, as the eval CLI prints them
                ev = {k: ev[k] for k in ("task", "sealed", "zero_diff", "ledger") if k in ev}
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
                           "accepted": passed})
            if passed:
                break
            previous = (final["engine"], final["core"])
        results[ds] = {"accepted": passed, "rounds_used": r}

    fa = audit.function_audit(b.box)
    sa = audit.spec_audit(b.box, engines)
    log = sandbox.tool_log(b)
    joined = "\n".join(transcripts)
    ta = audit.scan_transcript(joined, b.box)
    tokens = {"input": 0, "output": 0, "cache_creation": 0, "cache_read": 0}
    cost, models = 0.0, set()
    for t in transcripts:   # one result event per session; modelUsage is cumulative within a session
        for e in audit.events(t):
            if e.get("type") != "result":
                continue
            cost += float(e.get("total_cost_usd") or 0)
            for m, u in (e.get("modelUsage") or {}).items():
                models.add(m)
                tokens["input"] += int(u.get("inputTokens") or 0)
                tokens["output"] += int(u.get("outputTokens") or 0)
                tokens["cache_creation"] += int(u.get("cacheCreationInputTokens") or 0)
                tokens["cache_read"] += int(u.get("cacheReadInputTokens") or 0)
    core_versions = sorted({r["core"].get("version") for r in rounds if r["core"].get("ran") and r["core"].get("version")})
    pool_seed, injection_seed = seeds(cfg.variant)
    record = {
        "schema_version": 1, "run_id": run_id, "config": cfg.as_dict(),
        "started_at": started.isoformat(timespec="seconds"),
        "ended_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "wall_s": round(time.monotonic() - t0, 1),
        "git": git_fn(), "models": sorted(models),
        "prompts": {"template_sha256": sha256(template.read_bytes()),
                    "system_prompt_sha256": sha256(system_prompt.read_bytes()) if system_prompt else None, "sessions": sessions},
        "engine": engine_info(), "core": {"version": core_versions[0] if len(core_versions) == 1 else None,
                                          "versions_seen": core_versions},
        "data": {"variant": cfg.variant, "arm": cfg.arm, "pool": vp.pool, "pool_seed": pool_seed, "injection_seed": injection_seed,
                 "inputs_manifest_sha256": sha256((vp.inputs / "MANIFEST.json").read_bytes())},
        "knowledge": {"by_round": knowledge_by_round},
        "tokens": tokens, "cost_usd": round(cost, 6),
        "box": {"files_sha256": sha256(json.dumps(b.files, sort_keys=True).encode()),
                "tools_sha256": sha256(json.dumps(b.tools_sha, sort_keys=True).encode()), "tools_changed": sandbox.changed_tools(b)},
        "function_audit": {"function_files": [{k: f[k] for k in ("path", "name", "implementations", "sha256")} for f in fa["function_files"]],
                           "modules": [{k: m[k] for k in ("path", "sha256", "flags")} for m in fa["modules"]],
                           "callables": sa["callables"], "function_tests": sa["function_tests"], "spec_inputs": sa["spec_inputs"],
                           "flagged": {"modules": fa["flagged_modules"], "inputs_outside_inputs_dir": sa["inputs_outside_inputs_dir"],
                                       "unknown_functions_called": sa["unknown_functions_called"]}},
        "tool_log": {"calls": len(log), "by_caller": {c: sum(e["caller"] == c for e in log) for c in ("agent", "runner")},
                     "refused": [e.get("refused") for e in log if e.get("refused")],
                     "guard_blocked": sorted({g for e in log for g in e.get("guard_blocked", [])})},
        "transcript_audit": {"findings": ta["findings"], "permission_denials": ta["permission_denials"]},
        "rounds": rounds, "result": {"datasets": results},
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


def validate(record: dict[str, Any]) -> list[str]:
    """Why a record is invalid (empty = valid): its schema plus the CLAUDE.md fields that must be present."""
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    reasons = [f"{'/'.join(map(str, e.absolute_path)) or '(record)'}: {e.message}"
               for e in sorted(Draft202012Validator(schema).iter_errors(record), key=lambda e: list(map(str, e.absolute_path)))]
    for r in record.get("rounds", []):
        for s in r.get("sessions", []):
            if not s.get("has_result"):
                reasons.append(f"{r['dataset']} R{r['round']}: an agent session ended without a result event")
    return reasons
