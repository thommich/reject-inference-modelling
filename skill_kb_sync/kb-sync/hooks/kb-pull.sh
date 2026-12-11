#!/usr/bin/env bash
# Start-of-session hook: commit/push leftovers, pull the latest knowledge base,
# refresh the S3 mirror. Never fails the session; the outcome is in
#   python3 <kit>/kb_sync.py status
KIT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PY="${KB_PYTHON:-$(command -v python3 || command -v python)}"
"$PY" "$KIT_DIR/kb_sync.py" pull "$@" \
  || echo "[kb-sync] pull hook failed; run: $PY $KIT_DIR/kb_sync.py status"
exit 0
