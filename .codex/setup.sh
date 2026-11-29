#!/usr/bin/env bash
set -euo pipefail

# Idempotent Codex Cloud startup hook. Configure this file as the repository's
# environment setup command so every fresh environment registers the same skills.
CODEX_HOME="${CODEX_HOME:-${HOME:?HOME is required}/.codex}"
GSTACK_DIR="${GSTACK_DIR:-$CODEX_HOME/vendor/gstack}"
GSTACK_REPO="${GSTACK_REPO:-https://github.com/garrytan/gstack.git}"
GSTACK_REF="${GSTACK_REF:-0b7af8acfd2756e4ad99b6080c93844f88943c8f}"

mkdir -p "$CODEX_HOME"
if [ ! -d "$GSTACK_DIR/.git" ]; then
  if [ -e "$GSTACK_DIR" ]; then
    echo "Refusing to replace non-git path: $GSTACK_DIR" >&2
    exit 1
  fi
  git clone --filter=blob:none "$GSTACK_REPO" "$GSTACK_DIR"
fi

if [ "$(git -C "$GSTACK_DIR" remote get-url origin)" != "$GSTACK_REPO" ]; then
  echo "Existing gstack checkout has an unexpected origin: $GSTACK_DIR" >&2
  exit 1
fi
if [ "$(git -C "$GSTACK_DIR" rev-parse HEAD)" != "$GSTACK_REF" ]; then
  if [ -n "$(git -C "$GSTACK_DIR" status --porcelain)" ]; then
    echo "Refusing to replace a modified gstack checkout: $GSTACK_DIR" >&2
    exit 1
  fi
  git -C "$GSTACK_DIR" fetch --depth 1 origin "$GSTACK_REF"
  git -C "$GSTACK_DIR" checkout --detach FETCH_HEAD
fi

# Prefer the image's system Chromium when present. gstack supports this
# executable override; --no-browser prevents a redundant blocked CDN download.
if [ -z "${GSTACK_CHROMIUM_PATH:-}" ]; then
  for candidate in chromium chromium-browser google-chrome; do
    if command -v "$candidate" >/dev/null 2>&1; then
      GSTACK_CHROMIUM_PATH="$(command -v "$candidate")"
      break
    fi
  done
fi
export CODEX_HOME GSTACK_CHROMIUM_PATH

if [ -n "${GSTACK_CHROMIUM_PATH:-}" ]; then
  export GSTACK_CHROMIUM_NO_SANDBOX="${GSTACK_CHROMIUM_NO_SANDBOX:-1}"
  echo "Using system Chromium: $GSTACK_CHROMIUM_PATH"
else
  echo "No system Chromium found; browser use will be provided by GitHub Actions." >&2
fi

if ! command -v bun >/dev/null 2>&1; then
  for candidate in "${HOME:-}/.bun/bin/bun" /workspace/.bun/bin/bun; do
    if [ -x "$candidate" ]; then
      PATH="$(dirname "$candidate"):$PATH"
      break
    fi
  done
fi
if ! command -v bun >/dev/null 2>&1; then
  command -v npm >/dev/null 2>&1 || { echo "Bun is missing and npm is unavailable" >&2; exit 1; }
  mkdir -p "$CODEX_HOME/.npm-cache"
  export NPM_CONFIG_CACHE="$CODEX_HOME/.npm-cache"
  npm install --global --prefix "$CODEX_HOME/.bun" --allow-scripts=bun bun@1.4.2
  export PATH="$CODEX_HOME/.bun/bin:$PATH"
fi

"$GSTACK_DIR/setup" --host codex --no-browser

test -s "$CODEX_HOME/skills/gstack-upgrade/SKILL.md"
test -s "$CODEX_HOME/skills/gstack-review/SKILL.md"
test -s "$CODEX_HOME/skills/gstack-health/SKILL.md"
test -s "$CODEX_HOME/skills/gstack-qa/SKILL.md"
echo "gstack Codex skills are registered under $CODEX_HOME/skills"
