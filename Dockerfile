# syntax=docker/dockerfile:1
#
# Multi-stage image for freefall-opencode-bridge.
# The default final target is the small headless "runtime" image (bridge +
# CLI). Override PYTHON_VERSION / UID / GID with --build-arg if needed.
#
#   docker build -t freefall-opencode-bridge .
#   docker build --build-arg PYTHON_VERSION=3.13 -t freefall-opencode-bridge .

ARG PYTHON_VERSION=3.12

# -- build stage: install the project into an isolated virtualenv -----------
FROM python:${PYTHON_VERSION}-slim-bookworm AS builder

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /build

RUN python -m venv /opt/venv

COPY pyproject.toml LICENSE README.md ./
COPY src ./src

RUN /opt/venv/bin/pip install . \
    && /opt/venv/bin/python -c "import freefall_opencode_bridge; print(freefall_opencode_bridge.__version__)"

# -- runtime stage: headless bridge, non-root, loopback-only by default -----
FROM python:${PYTHON_VERSION}-slim-bookworm AS runtime

ARG UID=10001
ARG GID=10001

LABEL org.opencontainers.image.title="freefall-opencode-bridge" \
      org.opencontainers.image.description="Loopback OpenAI-compatible bridge that lets Freefall use OpenCode Go credentials" \
      org.opencontainers.image.source="https://github.com/martinf08/freefall-opencode-bridge" \
      org.opencontainers.image.licenses="MIT"

ENV PATH=/opt/venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    # Runtime paths inside the container (override with -e / compose).
    FREEFALL_BRIDGE_STATE_DIR=/state \
    FREEFALL_BRIDGE_OPENCODE_DB=/data/opencode/opencode.db \
    # Default listen address inside the container. The host should publish
    # this port on 127.0.0.1 only (see docs/docker.md).
    FREEFALL_BRIDGE_HOST=0.0.0.0 \
    FREEFALL_BRIDGE_PORT=18765 \
    FREEFALL_BRIDGE_ALLOW_NON_LOOPBACK=1

RUN groupadd --gid "${GID}" fob \
    && useradd --uid "${UID}" --gid "${GID}" --no-create-home --home-dir /home/fob --shell /usr/sbin/nologin fob \
    && mkdir -p /state /data/opencode /home/fob \
    && chown -R "${UID}:${GID}" /state /home/fob

COPY --from=builder /opt/venv /opt/venv
COPY docker/entrypoint.sh /usr/local/bin/fob-entrypoint
RUN chmod 0755 /usr/local/bin/fob-entrypoint

VOLUME ["/state"]
EXPOSE 18765

USER ${UID}:${GID}

HEALTHCHECK --interval=15s --timeout=5s --start-period=5s --retries=3 \
    CMD ["python", "-c", "import http.client,os,sys; port=int(os.environ.get('FREEFALL_BRIDGE_PORT','18765')); c=http.client.HTTPConnection('127.0.0.1', port, timeout=3); c.request('GET','/livez'); sys.exit(0 if c.getresponse().status==200 else 1)"]

ENTRYPOINT ["/usr/local/bin/fob-entrypoint"]
# No CMD: the entrypoint runs `fob serve` when no command is given, using
# FREEFALL_BRIDGE_HOST / FREEFALL_BRIDGE_PORT and friends, and forwards any
# other command (e.g. `doctor`, `test`, `env`, `sh`) as-is.
