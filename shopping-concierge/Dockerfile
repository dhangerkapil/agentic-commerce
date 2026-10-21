# Shopping Concierge — the API image. The agent is built from `Dockerfile.agent`.
#
# This solution deploys as two processes that share a codebase and almost nothing else:
#
#   Dockerfile         the BFF, which also serves the built SPA from web/dist at /
#                      -> Container App `ac-shopping-api`
#   Dockerfile.agent   the Responses-protocol container Foundry invokes
#                      -> Foundry agent `shopping-concierge-agent`
#
# They are separate files rather than two targets in one file because `azure.yaml`
# selects a Dockerfile by `docker.path`, and a build *target* is not among the
# documented fields of that block. One file with `--target` would have read better and
# would have rested on a field the schema reference does not list; twelve duplicated
# lines of base setup is the cheaper of the two mistakes to be wrong about.
#
# They are separate images rather than one image with a switch because the agent has no
# reason to carry a React build, and because the two fail differently on purpose:
# `api.py` degrades to the offline planner when the model is unreachable, and `host.py`
# refuses to start. An image that could be either would have to pick one of those
# behaviours at runtime, which is exactly the ambiguity host.py's module docstring is
# written to prevent.
#
# ## The editable install is deliberate
#
# `api.py` resolves the SPA as `Path(__file__).parent.parent.parent / "web" / "dist"`,
# so the package must stay at `/app/src/shopping_concierge/` and not be copied into
# site-packages. `pip install -e .` gives the console scripts and the dependency
# resolution while leaving that path relationship intact. A plain `pip install .` puts a
# second copy of the package in site-packages whose `__file__` points somewhere with no
# `web/` beside it, and the UI 404s while every API route works — a failure that looks
# like a frontend bug and is not.
#
# ## Ports
#
# Neither target hardcodes one. The API reads AC_API_PORT (default 8080); the agent
# reads PORT, which the platform sets, falling back to AC_HOST_PORT. EXPOSE below is
# documentation for a human, not a binding.

# ---------------------------------------------------------------------------------
# web — the SPA build. Only the api target consumes it.
# ---------------------------------------------------------------------------------
FROM node:22-alpine AS web

WORKDIR /build

# package.json and the lockfile first, so a source-only change does not re-resolve the
# dependency tree. `npm ci` rather than `npm install`: it installs exactly the lockfile
# and fails if the two have drifted, which is the property a reproducible build needs.
COPY web/package.json web/package-lock.json ./
RUN npm ci

COPY web/ ./
RUN npm run build


# ---------------------------------------------------------------------------------
# base — Python dependencies and the application source, shared by both targets.
# ---------------------------------------------------------------------------------
FROM python:3.12-slim AS base

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# pyproject first for the same layering reason as the lockfile above. The source is
# copied after, so editing a tool does not reinstall azure-identity.
COPY pyproject.toml README.md ./
COPY src/ ./src/
RUN pip install -e .

# Runs as a non-root user. Nothing here writes to the image, and the one path the
# application does write — the offline telemetry directory — is redirected to a
# writable location in each target.
RUN useradd --create-home --uid 10001 app && chown -R app:app /app
USER app


# ---------------------------------------------------------------------------------
# api — the BFF and the SPA. Container App.
# ---------------------------------------------------------------------------------
FROM base AS api

COPY --from=web --chown=app:app /build/dist ./web/dist

ENV AC_API_HOST=0.0.0.0 \
    AC_API_PORT=8080 \
    AC_TELEMETRY_DIR=/tmp/ac-telemetry

EXPOSE 8080

# The probe hits the application's own health route rather than the TCP port, because a
# uvicorn process that is listening but has failed to build the agent still accepts
# connections. /api/health is the endpoint that knows the difference, and it is also
# where a name collision with another workload surfaces, under `foreign_names`.
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import os,urllib.request,sys; \
sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:'+os.environ.get('AC_API_PORT','8080')+'/api/health', timeout=4).status==200 else 1)"

CMD ["shopping-api"]
