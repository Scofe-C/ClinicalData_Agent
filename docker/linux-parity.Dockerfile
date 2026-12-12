# Linux parity image: same uv.lock as Windows, code copied in (no repo mount).
# Build (from repo root):
#   docker build -f docker/linux-parity.Dockerfile -t clinical-agent-parity .
# Run: see docs/architecture/0002-linux-parity-via-docker.md
#
# Base images pinned by digest; bump only via the ADR.
FROM ghcr.io/astral-sh/uv:0.13.8@sha256:5cc1805e2426484abca4ad46ea783bab281fdb225fd82d8ce6d66a81254bac85 AS uv

FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

COPY --from=uv /uv /usr/local/bin/uv

ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_PYTHON_DOWNLOADS=never \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH=/opt/venv/bin:$PATH

WORKDIR /work

# Dependencies first (cached layer), resolved strictly from the committed lockfile.
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --frozen --no-install-project && rm -rf /root/.cache

# Code and tests (filtered by .dockerignore: no .env, excerpts, local notes, .git, build/).
COPY tools/ tools/
COPY tests/ tests/
COPY eval/ eval/
COPY runner/ runner/
COPY agent/prompts/ agent/prompts/
COPY agent/metrics/ agent/metrics/
COPY datagen/ datagen/
COPY pipeline/decisions/ pipeline/decisions/
COPY pipeline/sap/ pipeline/sap/

# Unprivileged runtime user; /out is the only writable mount at run time.
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin runner \
    && mkdir /out && chown runner /out
USER runner

CMD ["python", "-m", "tools.engine", "selftest"]
