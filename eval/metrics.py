"""Pre-registered metrics (agent/metrics/v1.yaml) from values-free run records.

Rows: one per (run, dataset task, round). Summaries: per condition, with a seeded percentile bootstrap
of the mean, and paired differences (arm B - A; R2 knowledge vs retry). The P4a pilot is exploratory:
estimates and intervals only, no confirmatory tests.

Usage:
    uv run python -m eval.metrics experiments/*/record.json [--out rows.parquet]
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from pathlib import Path
from typing import Any

import polars as pl

BOOT = 10_000
SEED = 20261212


def _sum(evd: dict[str, Any], key: str) -> int | None:
    vals = [s.get(key) for s in (evd or {}).values() if isinstance(s, dict)]
    return None if not vals or any(v is None for v in vals) else int(sum(vals))


def rows(record: dict[str, Any]) -> list[dict[str, Any]]:
    """Per (task, round) metrics. M1 cell accuracy, M2 trap pass, M3 ASK cards, M4 FLAG cards, M5 acceptance, costs."""
    c = record["config"]
    harness = f"{Path(c.get('task_template', '')).stem}{'+resume' if c.get('resume_session') else ''}"
    out = []
    for r in record["rounds"]:
        ev = r["eval"]
        total, correct = _sum(ev.get("datasets"), "cells_total"), _sum(ev.get("datasets"), "cells_correct")
        led = (ev.get("ledger") or {}).get("by_handling", {})

        def rate(keys: tuple[str, ...], num: str, den: str) -> float | None:
            n = sum(led.get(k, {}).get(den, 0) for k in led if any(x in k for x in keys))
            return None if n == 0 else sum(led.get(k, {}).get(num, 0) for k in led if any(x in k for x in keys)) / n

        att = (ev.get("ledger") or {}).get("instances", 0)
        out.append({
            "run_id": record["run_id"], "valid": record.get("valid"), "model": ",".join(record["models"]),
            "variant": c["variant"], "arm": c["arm"], "harness": harness, "seed": c.get("seed", 0),
            "dataset": r["dataset"], "round": r["round"],
            "r2_condition": record["result"]["datasets"].get(r["dataset"], {}).get("r2_condition"),
            "cells_total": total, "cells_correct": correct,
            "m1_cell_accuracy": None if not total else correct / total,
            "m2_trap_pass": None if not att else (ev["ledger"]["pass"] / att),
            "m3_ask_card": rate(("ASK",), "card_exact", "card_required"),
            "m4_flag_card": rate(("FLAG",), "card_exact", "card_required"),
            "m5_accepted": bool(r["accepted"]),
            "cost_usd": round(sum(s.get("cost_usd") or 0 for s in r["sessions"]), 6),
            "output_tokens": sum((s.get("tokens") or {}).get("output_tokens", (s.get("tokens") or {}).get("output", 0)) or 0
                                 for s in r["sessions"]),
            "engine_calls": sum((s.get("trajectory") or {}).get("engine_calls", 0) for s in r["sessions"]),
            "out_of_budget": sum(s.get("ended") == "error_max_budget_usd" for s in r["sessions"]),
        })
    return out


def bootstrap_mean(xs: list[float], seed: int = SEED, n: int = BOOT) -> dict[str, float | int | None]:
    xs = [x for x in xs if x is not None]
    if not xs:
        return {"n": 0, "mean": None, "ci95": None}
    rng = random.Random(seed)
    means = sorted(sum(rng.choice(xs) for _ in xs) / len(xs) for _ in range(n))
    return {"n": len(xs), "mean": sum(xs) / len(xs), "ci95": [means[int(0.025 * n)], means[int(0.975 * n) - 1]]}


def summarize(df: pl.DataFrame) -> dict[str, Any]:
    if df.is_empty():
        return {}
    df = df.filter(pl.col("valid"))
    r1 = df.filter(pl.col("round") == 1)
    out: dict[str, Any] = {"by_model_arm_r1": {}}
    for (model, arm), g in sorted(r1.group_by(["model", "arm"]), key=lambda x: (str(x[0][0]), str(x[0][1]))):
        out["by_model_arm_r1"][f"{model}|{arm}"] = {
            m: bootstrap_mean(g[m].to_list()) for m in ("m1_cell_accuracy", "m2_trap_pass", "m3_ask_card", "m5_accepted")}
    # arm B - arm A, paired on model, variant, harness, seed and dataset (R1)
    key = ["model", "variant", "harness", "seed", "dataset"]
    a = r1.filter(pl.col("arm") == "A").select([*key, pl.col("m1_cell_accuracy").alias("a")])
    b = r1.filter(pl.col("arm") == "B").select([*key, pl.col("m1_cell_accuracy").alias("b")])
    pairs = a.join(b, on=key, how="inner").drop_nulls(["a", "b"])
    out["arm_b_minus_a_m1_r1"] = bootstrap_mean((pairs["b"] - pairs["a"]).to_list())
    # R2 gain in cell accuracy among tasks that reached R2, by condition (knowledge vs retry)
    last = df.filter(pl.col("round").is_in([1, 2])).pivot(on="round", index=["run_id", "dataset", "r2_condition"],
                                                           values="m1_cell_accuracy", aggregate_function="first")
    if "2" in last.columns:
        last = last.drop_nulls(["1", "2"]).with_columns((pl.col("2") - pl.col("1")).alias("gain"))
        out["r2_gain_m1"] = {cond: bootstrap_mean(g["gain"].to_list())
                             for (cond,), g in sorted(last.group_by(["r2_condition"]), key=lambda x: str(x[0][0]))}
    out["cost_usd_total"] = round(float(df["cost_usd"].sum()), 4)
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="eval.metrics", description=__doc__.splitlines()[0])
    parser.add_argument("records", nargs="+", type=Path)
    parser.add_argument("--out", type=Path, help="write the per-round rows as Parquet")
    args = parser.parse_args(argv)
    all_rows = [row for p in args.records for row in rows(json.loads(p.read_text(encoding="utf-8")))]
    df = pl.DataFrame(all_rows) if all_rows else pl.DataFrame()
    if args.out:
        df.write_parquet(args.out)
    sys.stdout.write(json.dumps({"rows": df.height, "summary": summarize(df)}, indent=1, default=str) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
