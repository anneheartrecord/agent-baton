#!/bin/sh
# Install baton from a clone: put the CLI on PATH and the skill where agents look for skills.
#   ./install.sh            BATON_BIN_DIR=/usr/local/bin ./install.sh
set -eu

ROOT=$(cd "$(dirname "$0")" && pwd)
BIN_DIR=${BATON_BIN_DIR:-$HOME/.local/bin}

chmod +x "$ROOT/baton.py"
mkdir -p "$BIN_DIR"
ln -sf "$ROOT/baton.py" "$BIN_DIR/baton"
echo "cli    $BIN_DIR/baton -> $ROOT/baton.py"

# Claude Code, Codex, and agents that read ~/.agents/skills
for home in "$HOME/.claude" "$HOME/.codex" "$HOME/.agents"; do
  [ -d "$home" ] || continue
  target="$home/skills/baton"
  mkdir -p "$home/skills"
  if [ -e "$target" ] && [ ! -L "$target" ]; then
    echo "skip   $target exists and is not a symlink"
    continue
  fi
  ln -sfn "$ROOT/skills/baton" "$target"
  echo "skill  $target"
done

case ":$PATH:" in
  *":$BIN_DIR:"*) ;;
  *) echo "note   $BIN_DIR is not on PATH; add it to your shell profile" ;;
esac

cat <<'NEXT'

next:
  baton agents                         # what is installed
  baton agents --ping                  # one-word round trip to each agent
  claude mcp add baton -- baton mcp    # optional: the same tools over MCP
NEXT
