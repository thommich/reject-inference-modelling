#!/usr/bin/env bash
# End-of-session / end-of-analysis hook: commit knowledge-base changes that the skill
# marked complete, pull --rebase, push, refresh the S3 mirror.
# Cheap no-op (no network) when there is nothing to publish, so it is safe to run
# after every agent turn. Never fails the session.
KIT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PY="${KB_PYTHON:-$(command -v python3 || command -v python)}"
"$PY" "$KIT_DIR/kb_sync.py" push "$@" \
  || echo "[kb-sync] push hook failed; run: $PY $KIT_DIR/kb_sync.py status"
exit 0
