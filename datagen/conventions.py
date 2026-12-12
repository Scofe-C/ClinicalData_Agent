"""Study conventions (pipeline/conventions/study-conventions.yaml) for the judge-side ADaM derivation.

Each convention the derivation uses has a machine-readable `params` block. `load()` checks every block against what
`datagen.reference_derive_adam` implements and refuses anything else, so the file can never claim a convention the
derivation silently ignores. For an unruled entry (a stage-2 ASK trap) `params` holds the reference default.

    from datagen import conventions
    cv = conventions.load()
    cv["CV-17"]["inclusive"]
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

import yaml

FILE = Path(__file__).resolve().parents[1] / "pipeline" / "conventions" / "study-conventions.yaml"


class ConventionError(ValueError):
    pass


def _one_of(*allowed: Any) -> Callable[[Any], bool]:
    return lambda v: v in allowed


def _bool(v: Any) -> bool:
    return isinstance(v, bool)


def _columns(v: Any) -> bool:
    return isinstance(v, list) and all(isinstance(c, str) and c.isupper() for c in v)


def _positive_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v >= 0


def _text(v: Any) -> bool:
    return isinstance(v, str) and bool(v)


def _basetypes(v: Any) -> bool:
    return isinstance(v, dict) and all(isinstance(k, int) and isinstance(t, str) for k, t in v.items())


# what the derivation implements: id -> {param: check}
SUPPORTED: dict[str, dict[str, Callable[[Any], bool]]] = {
    "CV-01": {"placebo_zero_dose": _bool},
    "CV-02": {"time": _one_of("first", "last")},
    "CV-03": {"missing_last_end": _one_of("latest_available"), "time": _one_of("first", "last")},
    "CV-04": {"add_one": _bool},
    "CV-05": {"day_zero": _bool},
    "CV-06": {"day": _one_of("first"), "month": _one_of(1), "time": _one_of("first"), "not_before": _columns},
    "CV-07": {"day": _one_of("last"), "month": _one_of(12), "time": _one_of("last"), "not_after": _columns},
    "CV-08": {"day": _one_of("first"), "month": _one_of(1)},
    "CV-10": {"add_one": _one_of("when_non_negative", "never")},
    "CV-11": {"compare": _one_of("ASTDT"), "window_days": _positive_int},
    "CV-12": {"exclude_baseline_visit_on_start": _bool},
    "CV-13": {"method": _one_of("as_collected"), "no_visit_pattern": _text},
    "CV-14": {"dtype": _text, "statistic": _one_of("mean")},
    "CV-15": {"by_timepoint": _basetypes, "no_timepoint": _text},
    "CV-16": {"collected_only": _bool, "selection": _one_of("by_date")},
    "CV-17": {"inclusive": _bool},
    "CV-18": {"order_by": _columns, "pick": _one_of("first", "last")},
    "CV-19": {"no_baseline": _one_of("missing")},
    "CV-21": {"at_baseline_visit": _one_of("missing", "computed")},
    "CV-22": {"pchg_when_base_zero": _one_of("missing")},
    "CV-23": {"order_by": _columns, "pick": _one_of("first", "last")},
}
STATUSES = {"ruled", "unruled_trap", "ambiguous", "pending_expert"}


def check(doc: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """The params of every supported convention, or ConventionError listing every problem."""
    problems: list[str] = []
    entries = doc.get("conventions") or []
    ids = [e.get("id") for e in entries]
    problems += [f"{i}: listed twice" for i in sorted({i for i in ids if ids.count(i) > 1})]
    out: dict[str, dict[str, Any]] = {}
    for e in entries:
        cid = e.get("id")
        if e.get("status") not in STATUSES:
            problems.append(f"{cid}: status {e.get('status')!r} is not one of {sorted(STATUSES)}")
        if cid not in SUPPORTED:
            if "params" in e:
                problems.append(f"{cid}: has params, but the derivation reads none")
            continue
        p = e.get("params")
        if not isinstance(p, dict):
            problems.append(f"{cid}: params missing")
            continue
        spec = SUPPORTED[cid]
        problems += [f"{cid}.{k}: unknown parameter" for k in p if k not in spec]
        problems += [f"{cid}.{k}: missing" for k in spec if k not in p]
        problems += [f"{cid}.{k}: {p[k]!r} is not implemented" for k, ok in spec.items() if k in p and not ok(p[k])]
        out[cid] = p
    problems += [f"{cid}: missing from the file" for cid in SUPPORTED if cid not in ids]
    if problems:
        raise ConventionError("; ".join(problems))
    return out


def load(path: Path = FILE) -> dict[str, dict[str, Any]]:
    return check(yaml.safe_load(path.read_text(encoding="utf-8")))
