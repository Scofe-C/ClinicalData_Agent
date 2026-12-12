"""Engine CLI: yamaa selftest / check / run with JSON output, for runners and agents.

Every result carries the (sanitized) engine info so a run record can cite it.
Outputs never contain machine-local paths: paths under the working directory are
made relative, anything else that looks local is redacted.

Usage:
    uv run python -m tools.engine selftest [--out FILE]
    uv run python -m tools.engine check SPEC|PROJECT [--out FILE]
    uv run python -m tools.engine run SPEC|PROJECT [--save] [--out FILE]

Exit status: 0 succeeded, 1 failed or has error findings, 2 usage error.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path
from typing import Any

import yamaa
import yaml

from tools.check_no_local_paths import build_patterns, machine_identifiers

log = logging.getLogger("tools.engine")

SCHEMA_VERSION = 1
# Fields that must be identical across platforms for "same engine" (see U3 parity check).
PARITY_KEYS: tuple[str, ...] = ("version", "language_versions", "features")
# Fields recorded but expected to differ between hosts.
RECORD_ONLY_KEYS: tuple[str, ...] = ("host", "host_version", "platform")
INFO_KEYS: tuple[str, ...] = PARITY_KEYS + RECORD_ONLY_KEYS
REDACTED = "<redacted>"


# --------------------------------------------------------------------------- sanitizing
def _root_prefixes(root: Path) -> list[str]:
    r = str(root.resolve())
    variants = {r, r.replace("\\", "/"), r.replace("/", "\\")}
    return sorted(variants, key=len, reverse=True)


def scrub(obj: Any, root: Path | None = None) -> Any:
    """Return a copy of obj with local paths made root-relative or redacted."""
    root = root or Path.cwd()
    prefixes = _root_prefixes(root)
    patterns = build_patterns(machine_identifiers())

    def _s(v: Any) -> Any:
        if isinstance(v, str):
            for p in prefixes:
                if p and p.lower() in v.lower():
                    idx = v.lower().index(p.lower())
                    rest = v[idx + len(p):].lstrip("\\/").replace("\\", "/")
                    v = v[:idx] + (rest or ".")
            if any(pat.search(v) for pat in patterns.values()):
                return REDACTED
            return v
        if isinstance(v, dict):
            return {k: _s(x) for k, x in v.items()}
        if isinstance(v, (list, tuple)):
            return [_s(x) for x in v]
        return v

    return _s(obj)


def engine_info() -> dict[str, Any]:
    """yamaa.info() restricted to known keys and sanitized."""
    raw = yamaa.info()
    unknown = sorted(set(raw) - set(INFO_KEYS))
    if unknown:
        log.warning("dropping unrecognized info keys: %s", unknown)
    missing = [k for k in INFO_KEYS if k not in raw]
    if missing:
        raise RuntimeError(f"yamaa.info() lacks expected keys: {missing}")
    return scrub({k: raw[k] for k in INFO_KEYS})


# --------------------------------------------------------------------------- helpers
def table_rows(table: Any) -> list[dict[str, Any]]:
    """yamaa.Table -> list of dicts with None-valued fields dropped."""
    return [{k: v for k, v in row.items() if v is not None} for row in table.to_pylist()]


def _spec_arg(path: Path) -> str:
    """Pass yamaa a cwd-relative path when possible, so its messages stay relative."""
    p = path.resolve()
    try:
        return p.relative_to(Path.cwd().resolve()).as_posix()
    except ValueError:
        return str(p)


def _has_errors(issues: list[dict[str, Any]]) -> bool:
    return any(i.get("severity") == "error" for i in issues)


def _emit(result: dict[str, Any], out: Path | None) -> None:
    text = json.dumps(scrub(result), indent=2, ensure_ascii=False, default=str)
    if out:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text + "\n", encoding="utf-8", newline="\n")
        log.info("wrote %s", out.as_posix())
    print(text)


def _base(command: str) -> dict[str, Any]:
    return {"schema_version": SCHEMA_VERSION, "command": command, "engine": engine_info()}


# --------------------------------------------------------------------------- commands
def cmd_selftest() -> dict[str, Any]:
    st = yamaa.selftest()
    return {
        **_base("selftest"),
        "status": st.status,
        "cases": table_rows(st.cases),
    }


def _is_project(path: Path) -> bool:
    """A yamaa file declares its kind in `type:`; projects carry functions and several specs."""
    try:
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError, UnicodeDecodeError):
        return False
    return isinstance(doc, dict) and doc.get("type") == "project"


def cmd_check(spec: Path) -> dict[str, Any]:
    res = _base("check")
    res["spec"] = _spec_arg(spec)
    try:
        target = yamaa.project(res["spec"]) if _is_project(spec) else yamaa.spec(res["spec"])
        chk = target.check()
        res.update(status=chk.status, issues=table_rows(chk.issues))
    except yamaa.Error as e:
        res.update(status="error", message=str(e), issues=table_rows(e.issues))
    return res


def cmd_run(spec: Path, save: bool) -> dict[str, Any]:
    res = _base("run")
    res["spec"] = _spec_arg(spec)
    try:
        if _is_project(spec):
            prun = yamaa.project(res["spec"]).run()
            res.update(status=prun.status, issues=table_rows(prun.issues),
                       members={n: {"status": prun[n].status} for n in prun.names})
            for n in prun.names:
                if prun[n].status == "succeeded" and prun[n].output is not None:
                    o = prun[n].output
                    res["members"][n].update(rows=o.num_rows, columns=list(o.column_names))
            if save and prun.status == "succeeded":
                res["saved"] = prun.save()
            return res
        run = yamaa.spec(res["spec"]).run()
        res.update(status=run.status, issues=table_rows(run.issues))
        if run.status == "succeeded":
            out = run.output
            res["output"] = {"rows": out.num_rows, "columns": list(out.column_names)}
            if save:
                res["saved"] = run.save()
    except yamaa.Error as e:
        res.update(status="error", message=str(e), issues=table_rows(e.issues))
    return res


def cmd_submission(project: Path, section: str | None, created: str | None) -> dict[str, Any]:
    """Compose a project's submission: each section's transport files and its define.xml (yamaa submission)."""
    res = _base("submission")
    res["spec"] = _spec_arg(project)
    if not _is_project(project):
        res.update(status="error", message="submission takes a project file (type: project)", issues=[])
        return res
    try:
        sub = yamaa.project(res["spec"]).submission(section, created=created)
        res.update(status=sub.status, issues=table_rows(sub.issues))
        if sub.status == "succeeded":
            res["saved"] = sub.save()
    except yamaa.Error as e:
        res.update(status="error", message=str(e), issues=table_rows(e.issues))
    return res


def exit_code(result: dict[str, Any]) -> int:
    ok = result.get("status") == "succeeded" and not _has_errors(result.get("issues", []))
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s",
                        stream=sys.stderr)
    parser = argparse.ArgumentParser(prog="tools.engine", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    p_self = sub.add_parser("selftest", help="run yamaa selftest and record engine info")
    p_chk = sub.add_parser("check", help="static check of a spec (reads no data)")
    p_chk.add_argument("spec", type=Path)
    p_run = sub.add_parser("run", help="run a spec")
    p_run.add_argument("spec", type=Path)
    p_run.add_argument("--save", action="store_true", help="write declared outputs")
    p_sub = sub.add_parser("submission", help="compose a project's define.xml and transport files")
    p_sub.add_argument("spec", type=Path, help="project file")
    p_sub.add_argument("--section", choices=["sdtm", "adam", "send"])
    p_sub.add_argument("--created", help="creation time written into define.xml (ISO 8601); fixed for reproducible files")
    for p in (p_self, p_chk, p_run, p_sub):
        p.add_argument("--out", type=Path, help="also write the JSON result to this file")
    args = parser.parse_args(argv)

    if args.command == "selftest":
        result = cmd_selftest()
    elif args.command == "check":
        result = cmd_check(args.spec)
    elif args.command == "submission":
        result = cmd_submission(args.spec, args.section, args.created)
    else:
        result = cmd_run(args.spec, args.save)

    _emit(result, args.out)
    code = exit_code(result)
    log.info("%s: %s (exit %d)", args.command, result.get("status"), code)
    return code


if __name__ == "__main__":
    sys.exit(main())
