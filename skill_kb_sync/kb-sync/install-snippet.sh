#!/usr/bin/env bash
# ---------------------------------------------------------------------------------------
# Fragment to MERGE into the skill's existing installer (it is not a standalone installer).
# It replaces whatever the installer did for `gh auth` and the old gh-based hooks.
#
# <<REPLACE>> REPO_DIR: how your installer already refers to the repo root.
# <<REPLACE>> wiring: if the installer already wires hooks to OpenCode events, point that
#             wiring at kb-pull.sh / kb-push.sh instead of copying the reference plugin.
# ---------------------------------------------------------------------------------------
REPO_DIR="${REPO_DIR:-$(git rev-parse --show-toplevel)}"
KIT="$REPO_DIR/kb-sync"

# 1. prerequisites (no gh)
command -v git >/dev/null || { echo "git is required"; exit 1; }
PY="$(command -v python3 || command -v python)" || { echo "python3 is required"; exit 1; }
"$PY" - <<'EOF' || echo "warning: boto3 missing -> the optional S3 mirror will be skipped"
import boto3
EOF

# 2. make the hooks executable and keep the per-user state out of the repo
chmod +x "$KIT/hooks/"*.sh "$KIT/kb_sync.py"
mkdir -p "$HOME/.config/mv-skill" && chmod 700 "$HOME/.config/mv-skill"

# 3. wire the hooks into OpenCode (see README "Wiring the hooks")
#    <<REPLACE>> with your installer's existing mechanism, e.g.:
#    mkdir -p "$OPENCODE_PROJECT/.opencode/plugin"
#    sed "s#<<SKILL_REPO_DIRNAME>>/kb-sync#${KIT#$HOME/}#" "$KIT/opencode/kb-sync.plugin.ts" \
#        > "$OPENCODE_PROJECT/.opencode/plugin/kb-sync.ts"

# 4. one-time credential setup, only when a person is at the terminal
if [ -t 0 ] && [ -t 1 ]; then
  if [ "$("$PY" "$KIT/kb_sync.py" status --json | "$PY" -c 'import json,sys; print(json.load(sys.stdin)["credentials"])')" = "MISSING" ]; then
    echo "The skill shares its knowledge base through GitHub. Let's store your token once."
    "$PY" "$KIT/kb_sync.py" login || echo "Login skipped/failed. Run later: $PY $KIT/kb_sync.py login"
  fi
else
  echo "Not an interactive terminal: run '$PY $KIT/kb_sync.py login' yourself once."
fi
