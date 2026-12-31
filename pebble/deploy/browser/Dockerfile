# Sandboxed Chromium for the `browser` tool.  See README.md.
FROM python:3.12-slim-trixie

ARG AGENT_BROWSER_VERSION=0.45.1
ARG TARGETARCH
RUN apt-get update \
    && apt-get install -y --no-install-recommends chromium fonts-noto-cjk fonts-noto-color-emoji ca-certificates curl \
    && case "${TARGETARCH:-$(dpkg --print-architecture)}" in \
         arm64) f=agent-browser-linux-arm64 h=dfb777dc8730ed24ddbb9f832265307d3027c302660a04bd6c83f60fc7dc78c3 ;; \
         amd64) f=agent-browser-linux-x64 h=02a8212b11c45807eea77cee4dd3cd394f5b7574106d3b7f9d289fc23b934603 ;; \
         *) echo "unsupported architecture" >&2; exit 1 ;; \
       esac \
    && curl -fsSL -o /usr/local/bin/agent-browser \
         "https://github.com/vercel-labs/agent-browser/releases/download/v${AGENT_BROWSER_VERSION}/$f" \
    && echo "$h  /usr/local/bin/agent-browser" | sha256sum -c - \
    && chmod 755 /usr/local/bin/agent-browser \
    && apt-get purge -y curl && apt-get autoremove -y && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir "starlette>=1.3.1" "uvicorn>=0.34" "websockets>=15" "cryptography>=44" \
    && useradd --create-home browser \
    && install -d -o browser -g browser -m 700 /logins

COPY --chmod=755 chromium-sandboxed /usr/local/bin/chromium-sandboxed
WORKDIR /srv
COPY server.py browser_logins.py gateway.py policy.json ./
USER browser
ENV AGENT_BROWSER_EXECUTABLE_PATH=/usr/local/bin/chromium-sandboxed \
    AGENT_BROWSER_ACTION_POLICY=/srv/policy.json \
    AGENT_BROWSER_STREAM_QUALITY=60 \
    HOME=/home/browser
EXPOSE 8000
CMD ["python", "server.py"]
