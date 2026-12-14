#!/usr/bin/env bash
set -euo pipefail

REPO_URL="${CLI_STATUSLINE_REPO:-https://github.com/ahuili/cli-statusline.git}"
INSTALL_DIR="${CLI_STATUSLINE_DIR:-$HOME/.local/share/cli-statusline}"

# If run from a local checkout containing install.py, run in-place.
SCRIPT_DIR=""
if [ -n "${BASH_SOURCE[0]:-}" ] && [ -f "${BASH_SOURCE[0]}" ]; then
  SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
fi

if [ -n "$SCRIPT_DIR" ] && [ -f "$SCRIPT_DIR/install.py" ]; then
  exec python3 "$SCRIPT_DIR/install.py" "$@"
fi

if ! command -v git >/dev/null 2>&1; then
  echo "Error: git is required for remote installation." >&2
  exit 1
fi
if ! command -v python3 >/dev/null 2>&1; then
  echo "Error: python3 is required." >&2
  exit 1
fi

mkdir -p "$(dirname "$INSTALL_DIR")"
if [ -d "$INSTALL_DIR/.git" ]; then
  echo "Updating $INSTALL_DIR ..."
  git -C "$INSTALL_DIR" pull --ff-only
else
  echo "Cloning $REPO_URL -> $INSTALL_DIR ..."
  git clone --depth 1 "$REPO_URL" "$INSTALL_DIR"
fi

exec python3 "$INSTALL_DIR/install.py" "$@"
