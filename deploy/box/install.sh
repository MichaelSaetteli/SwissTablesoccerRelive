#!/bin/bash
# Sets up a fresh Raspberry Pi as upload box. Start it like this:
#   curl -fsSL https://raw.githubusercontent.com/MichaelSaetteli/SwissTablesoccerRelive/main/deploy/box/install.sh | sudo bash
# Another branch (for tests): ... | sudo bash -s -- <branch>
# Safe to repeat: the guided part skips what is already done.
set -euo pipefail

REPO=https://github.com/MichaelSaetteli/SwissTablesoccerRelive.git
BASE=/opt/sts-upload-box

# In a function, so that a download that breaks off half way runs nothing.
main() {
  local branch=${1:-main}
  if [ "$(id -u)" -ne 0 ]; then
    echo "Bitte mit sudo starten." >&2
    exit 1
  fi
  if ! command -v apt-get >/dev/null; then
    echo "Das ist kein Raspberry Pi OS." >&2
    exit 1
  fi

  echo "Einen Moment, die Box-Software wird geholt ..."
  apt-get update -qq
  apt-get install -y -qq git python3 curl >/dev/null

  mkdir -p "$BASE"
  if [ ! -d "$BASE/repo.git" ]; then
    git init -q --bare "$BASE/repo.git"
    git -C "$BASE/repo.git" remote add origin "$REPO"
  fi
  echo "$branch" > "$BASE/branch"
  git -C "$BASE/repo.git" fetch -q --depth 1 origin "refs/heads/$branch"

  local work
  work=$(mktemp -d)
  git -C "$BASE/repo.git" archive FETCH_HEAD | tar -x -C "$work"
  cd "$work"
  # The questions need the keyboard: stdin is this script when piped.
  local code=0
  PYTHONDONTWRITEBYTECODE=1 python3 -m upload_box.setup </dev/tty || code=$?
  cd /
  rm -rf "$work"
  exit "$code"
}

main "$@"
