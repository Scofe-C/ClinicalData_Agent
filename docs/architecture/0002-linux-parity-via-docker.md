# ADR 0002 — Linux parity via a hardened Docker image

- Status: accepted (2026-12-11)
- Context: CLAUDE.md requires dev on Windows and runs on Linux, with identical engine behaviour. The dev machine has Docker Desktop and no Linux distribution.

## Decision
Verify Linux behaviour in a Docker image built from `docker/linux-parity.Dockerfile`.

- **Same dependencies.** `uv sync --frozen` from the committed `uv.lock`. Base images are pinned by digest: `python:3.12-slim` (Debian 13, glibc 2.41 ≥ manylinux_2_28) and `ghcr.io/astral-sh/uv:0.13.8`.
- **Copy code in, do not mount it.**
  - `.dockerignore` is an allow-list: `pyproject.toml`, `uv.lock`, `.python-version`, `tools/`, `tests/`, `eval/`, `datagen/`.
  - The container never sees `.env`, `pipeline/standards/excerpts/`, local notes, `.git`, `build/` or anything outside the repo.
  - Rebuild the image after code changes.
- **Hardened runtime:**
  - `--network none` (the build installs dependencies).
  - Non-root uid 10001.
  - `--read-only` root filesystem with `--tmpfs /tmp`.
  - `--cap-drop ALL` and `--security-opt no-new-privileges`.
  - A single writable bind mount, `build/linux` → `/out`.
  - The container gets no host environment variables.
- **What "parity" means** (`tools/parity.py`):
  - Engine `version`, `language_versions` and `features` are equal.
  - Selftest results are equal.
  - Every spec or project under `tests/engine_probes/` and `tests/fixtures/engine_tool/` gives:
    - the same status;
    - the same issue signature (severity, phase, condition, rule, spec path);
    - the same output SHA-256. The hash covers the Arrow schema plus rows in output order. Values are type-tagged, and floats are exact `repr`.
  - `host_version` and `platform`: recorded only.

## Commands (repo root)
```
docker build -f docker/linux-parity.Dockerfile -t clinical-agent-parity .
docker run --rm --network none --read-only --tmpfs /tmp --cap-drop ALL \
  --security-opt no-new-privileges -v "<repo>/build/linux:/out" clinical-agent-parity \
  python -m tools.parity collect --label linux --out /out/parity-linux.json
uv run python -m tools.parity collect --label windows --out build/parity-windows.json
uv run python -m tools.parity compare build/parity-windows.json build/linux/parity-linux.json
```
`<repo>` is the absolute repo root. Docker requires it for bind mounts: `${PWD}` in PowerShell or `$(pwd)` in bash. Run pytest in the image the same way, with `python -m pytest -q -p no:cacheprovider`.

## Consequences
- The repo-wide local-path gate (`test_repo_has_no_local_paths`) skips in the image, because git is absent. It runs on the host, where commits happen.
- Python patch levels differ (Windows 3.12.13 from uv, image 3.12.16). Accepted: the engine is a Rust abi3 wheel, and the parity check measures it directly. Revisit if a probe diverges.
- Baseline result (2026-12-11): selftest 5/5 on both platforms; pytest 42 passed and 1 skipped in the image; parity compare found 0 differences.

## Alternatives rejected
- **Bind-mount the repo read-only.** It exposes `.env`, local excerpts and notes to the container.
- **Install WSL Ubuntu.** It is harder to pin and reproduce. It needs a manual install.
