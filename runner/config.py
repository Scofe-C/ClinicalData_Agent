"""Experiment config (experiments/<name>.yaml) and the variant's judge-side paths."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

STAGE1_DATASETS = ("dm", "ae", "ex", "ds", "sv", "vs")
STAGE2_DATASETS = ("adsl", "adae", "advs")
DATASETS = {1: STAGE1_DATASETS, 2: STAGE2_DATASETS}
VARIANTS = ("clean", "dev", "test")


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class RunConfig:
    name: str
    variant: str
    arm: str
    datasets: list[str]
    model: str
    agent_prompt: str | None = None          # system prompt file (repo-relative), appended to Claude Code's own
    lookup_prompt: str | None = None         # knowledge-lookup system prompt: a lookup session opens R2
    task_template: str = "agent/prompts/task-stage1.v1.md"
    max_rounds: int = 3
    budget_usd: float = 2.0                  # per agent session
    resume_session: bool = False             # harness: the in-round revision resumes the first session
    knowledge_control: bool = False          # R2 control: a seeded half of the tasks get a plain retry instead
    seed: int = 0                            # for the R2 assignment
    stage: int = 1
    agent: str = "claude"                    # claude | scripted (tests)
    define: bool = False                     # stage 2: the agent composes define.xml; define-vs-data check in round
    r2_condition: str | None = None          # fixed R2 condition (knowledge | retry), for one-dataset runs that split a set
    precheck: bool = False                   # stage 1: the pre-check listing (tools.precheck, no AI) is an input
    extra: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {k: getattr(self, k) for k in ("name", "stage", "variant", "arm", "datasets", "model", "agent_prompt",
                                               "lookup_prompt", "task_template", "max_rounds", "budget_usd", "resume_session", "knowledge_control",
                                               "seed", "agent", "define", "r2_condition", "precheck")}


def parse(doc: dict[str, Any]) -> RunConfig:
    known = {"name", "stage", "variant", "arm", "datasets", "model", "agent_prompt", "lookup_prompt", "task_template",
             "max_rounds", "budget_usd", "resume_session", "knowledge_control", "seed", "agent", "define", "r2_condition",
             "precheck"}
    unknown = sorted(set(doc) - known)
    if unknown:
        raise ConfigError(f"unknown config keys: {unknown}")
    for k in ("name", "variant", "arm", "datasets", "model"):
        if k not in doc:
            raise ConfigError(f"config needs {k!r}")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,40}", str(doc["name"])):
        raise ConfigError("name: lower-case letters, digits and dashes")
    stage = doc.get("stage", 1)
    if stage not in DATASETS:
        raise ConfigError("stage must be 1 or 2")
    if doc["variant"] not in VARIANTS:
        raise ConfigError(f"variant must be one of {VARIANTS}")
    if doc["arm"] not in ("A", "B"):
        raise ConfigError("arm must be A or B")
    ds = [str(d).lower() for d in doc["datasets"]]
    bad = [d for d in ds if d not in DATASETS[stage]]
    if not ds or bad or len(set(ds)) != len(ds):
        raise ConfigError(f"datasets: a non-empty list from {DATASETS[stage]}, no repeats")
    rounds = int(doc.get("max_rounds", 3))
    if not 1 <= rounds <= 3:
        raise ConfigError("max_rounds: 1 to 3")
    if doc.get("agent", "claude") not in ("claude", "scripted"):
        raise ConfigError("agent: claude or scripted")
    if doc.get("define") and stage != 2:
        raise ConfigError("define: stage 2 only")
    if doc.get("precheck") and stage != 1:
        raise ConfigError("precheck: stage 1 only")
    if doc.get("r2_condition") not in (None, "knowledge", "retry"):
        raise ConfigError("r2_condition: knowledge or retry")
    if doc.get("r2_condition") and doc.get("knowledge_control"):
        raise ConfigError("r2_condition fixes the R2 condition; knowledge_control draws it: use one")
    return RunConfig(name=doc["name"], variant=doc["variant"], arm=doc["arm"], datasets=ds, model=str(doc["model"]), stage=stage,
                     agent_prompt=doc.get("agent_prompt"), lookup_prompt=doc.get("lookup_prompt"), task_template=doc.get("task_template", RunConfig.task_template),
                     max_rounds=rounds, budget_usd=float(doc.get("budget_usd", 2.0)), agent=doc.get("agent", "claude"),
                     resume_session=bool(doc.get("resume_session", False)),
                     knowledge_control=bool(doc.get("knowledge_control", False)), seed=int(doc.get("seed", 0)),
                     define=bool(doc.get("define", False)), r2_condition=doc.get("r2_condition"),
                     precheck=bool(doc.get("precheck", False)))


def load(path: Path) -> RunConfig:
    return parse(yaml.safe_load(path.read_text(encoding="utf-8")) or {})


@dataclass(frozen=True)
class VariantPaths:
    inputs: Path
    expected: Path
    ledger: Path | None
    pool: str


def variant_paths(ref: Path, variant: str, stage: int = 1) -> VariantPaths:
    """Judge-side locations. clean: the pool's own data, no ledger; dev/test: expected + ledger (ADR 0007).
    Stage 2 reads the stage-2 bundle and is scored on the expected ADaM with the stage-2 ledger (P4b U5)."""
    if stage == 2:
        pool = "test80" if variant == "test" else "pool80"
        if variant == "clean":
            return VariantPaths(ref / "inputs-stage2" / "clean", ref / pool / "adam", None, pool)
        return VariantPaths(ref / "inputs-stage2" / variant, ref / "expected" / variant / "adam",
                            ref / "ledger" / f"{variant}-stage2.json", pool)
    if variant == "clean":
        return VariantPaths(ref / "inputs" / "clean", ref / "pool80" / "sdtm", None, "pool80")
    pool = "pool80" if variant == "dev" else "test80"
    return VariantPaths(ref / "inputs" / variant, ref / "expected" / variant / "sdtm", ref / "ledger" / f"{variant}.json", pool)


def unit(dataset: str, expected_names: set[str], stage: int = 1) -> list[str]:
    """A task's datasets: the domain and, if the expected data has it, its SUPP dataset (stage 1); stage 2: itself."""
    if stage == 2:
        return [dataset]
    supp = f"supp{dataset}"
    return [dataset, supp] if supp in expected_names else [dataset]
