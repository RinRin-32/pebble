# =============================================================================
# Turnstone — Docker build with uv for reproducible, locked installs
# Single image for all services: server, console, channel, eval
# =============================================================================

FROM python:3.14-slim

LABEL org.opencontainers.image.title="pebble" \
      org.opencontainers.image.description="Multi-node AI orchestration platform"

COPY --from=ghcr.io/astral-sh/uv:0.11.29 /uv /usr/local/bin/uv

# Remove the slim image's man page exclusion so man-db has actual content
RUN rm -f /etc/dpkg/dpkg.cfg.d/docker

# System dependencies: psycopg (libpq5), developer tooling for agent workflows.
# ripgrep is the preferred backend for the search tool — natively bounds
# per-line, per-file, and per-filesize so pathological inputs (minified
# bundles, training-data JSONL with multi-MB single records) can't OOM us.
# ffmpeg transcodes omni STT uploads (browser webm/opus) to the 16 kHz mono
# WAV the omni chat-audio lane decodes.
#
# gh is here for the DISPATCHED AGENTS rather than for pebble itself: asked to
# open a pull request, the agent CLIs reach for `gh pr create` on their own,
# and flail if it is missing.  It has no login: pebble opens pull requests.
RUN apt-get update && apt-get upgrade -y && apt-get install -y --no-install-recommends \
    libpq5 git curl jq man-db manpages procps file ripgrep ffmpeg \
    gh tini libcap2-bin \
    && rm -rf /var/lib/apt/lists/*

# Two programs that other processes of the same user cannot look into.  The
# kernel refuses that for a process with a capability the reader lacks.  This one
# is never switched on (+p, not +ep) and not passed on.  Mode 0711 alone is not
# enough: Docker starts programs while it still has root's rights to files.
# Drop all capabilities of the container or none (`cap_drop`): without only
# NET_BIND_SERVICE neither of the two works, and both programs are readable.
# - tini is process 1 and holds the whole environment.  It collects orphaned
#   processes and passes signals on.
# - cleanenv is `env` under another name.  Docker gives everything it starts in
#   the container the whole environment (health checks, `docker exec`);
#   `cleanenv -i` starts a program without it.
RUN install -o root -g root -m 0711 /usr/bin/env /usr/local/bin/cleanenv \
    && chmod 0711 /usr/bin/tini \
    && setcap cap_net_bind_service+p /usr/bin/tini \
    && setcap cap_net_bind_service+p /usr/local/bin/cleanenv

# Node.js LTS (for npx-based MCP servers like @modelcontextprotocol/server-github)
COPY --from=node:24-slim /usr/local/bin/node /usr/local/bin/node
COPY --from=node:24-slim /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx

# Non-root user
RUN useradd --create-home --shell /bin/bash turnstone

WORKDIR /app

# Install dependencies first (cached layer — only re-runs when deps change)
COPY pyproject.toml uv.lock README.md LICENSE NOTICE THIRD-PARTY-NOTICES ./
RUN uv sync --frozen --no-install-project --no-dev \
    --no-compile --extra all

# Install the project itself
COPY pebble/ pebble/
RUN uv sync --frozen --no-dev \
    --no-compile --extra all

# Compile bytecode in a separate step (avoids fd exhaustion during install)
RUN python -m compileall -q .venv pebble/

# Add venv to PATH so entry points are found
ENV PATH="/app/.venv/bin:$PATH"

# Health check script (stdlib only, no pip deps needed)
COPY docker/healthcheck.py /usr/local/bin/healthcheck.py

# Entrypoint script — runs migrations before starting
COPY docker/entrypoint.sh /usr/local/bin/entrypoint.sh

# Data directory — SQLite DB is created in CWD
WORKDIR /data
RUN chown turnstone:turnstone /data
# Where entrypoint.sh leaves a note for the health check.
RUN install -d -o turnstone -g turnstone /run/pebble

# Nix config only — the STORE itself is NOT baked in.  A ~1GB /nix layer made
# the image heavy and, worse, ephemeral: every toolchain downloaded at runtime
# was lost on the next rebuild.  Instead compose populates a persistent
# nix-store volume once, via a one-shot init service (see compose.yaml), and
# every node mounts it.  That keeps this image slim and makes toolchains
# survive rebuilds.  Without that volume, setup_env simply reports Nix as
# unavailable and dispatch falls back to the base image's runtimes.
RUN mkdir -p /etc/nix \
    && printf 'experimental-features = nix-command flakes\nsandbox = false\nbuild-users-group =\n' > /etc/nix/nix.conf
# Commands can write to /nix, so it comes LAST for the server, which would
# otherwise run whatever a command puts there under the name of git or python.
# Commands get it first (pebble/core/env.py, command_env).
ENV PATH="${PATH}:/nix/var/nix/profiles/default/bin" \
    PEBBLE_COMMAND_PATH="/nix/var/nix/profiles/default/bin"

# Pre-create the agent credential directories, owned by the runtime user.
# Docker creates a missing bind-mount PARENT as root, which leaves the CLI
# unable to write its own state next to the mounted credential file
# (opencode fails with EACCES on mkdir .../opencode/repos). Creating them here
# means a file mount lands in an already-correct directory.
RUN mkdir -p /home/turnstone/.local/share/opencode /home/turnstone/.claude \
    && chown -R turnstone:turnstone /home/turnstone

# Workspace mount point — bind-mount a host directory here
RUN mkdir -p /workspace && chown turnstone:turnstone /workspace

# Coding-agent CLIs for dispatch (pebble/core/agents/*).  The image already
# carries node+npm for these; each is optional at runtime — the adapter reports
# a clean "not installed" instead of failing the workstream, so a slimmer build
# can drop this layer.  Credentials are NOT baked in: they arrive per-run as env
# (console settings) or via a read-only mount of the operator's host login.
RUN npm install -g --no-fund --no-audit \
        @anthropic-ai/claude-code \
        opencode-ai \
        @colbymchenry/codegraph \
    && npm cache clean --force \
    && claude --version && opencode --version && codegraph --version

USER turnstone

# Wire the codegraph MCP server into every agent CLI. Must run as the RUNTIME
# user: the installer writes into $HOME, so doing this as root would configure
# /root and leave the actual agent unwired. Non-fatal — dispatch still works
# without the graph, just with more grepping.
RUN codegraph install -t claude,opencode,codex -y --location global || true


ENTRYPOINT ["/usr/bin/tini", "--", "/usr/local/bin/entrypoint.sh"]

# Default command (overridden per service in compose.yaml)
CMD ["pebble-server", "--host", "0.0.0.0", "--port", "8080"]
