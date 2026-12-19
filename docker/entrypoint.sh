#!/bin/sh
# Container entrypoint for freefall-opencode-bridge.
#
#   docker run IMAGE                 -> fob serve (0.0.0.0:18765 inside the container)
#   docker run IMAGE doctor          -> fob doctor
#   docker run IMAGE fob test        -> explicit binary/subcommand also works
#   docker run IMAGE sh              -> shell for debugging
set -eu

: "${FREEFALL_BRIDGE_STATE_DIR:=/state}"
: "${FREEFALL_BRIDGE_OPENCODE_DB:=/data/opencode/opencode.db}"
export FREEFALL_BRIDGE_STATE_DIR FREEFALL_BRIDGE_OPENCODE_DB

if [ "$#" -eq 0 ]; then
  set -- fob serve
else
  case "$1" in
    serve|up|down|status|install|uninstall|doctor|test|env|freefall|version)
      set -- fob "$@"
      ;;
  esac
fi

exec "$@"
