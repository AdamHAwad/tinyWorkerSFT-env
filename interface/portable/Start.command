#!/bin/sh
# No package manager or interpreter lookup. This also works from Finder.
set -eu
umask 077
PATH=/usr/bin:/bin:/usr/sbin:/sbin
export PATH
unset CDPATH PYTHONPATH PYTHONHOME NODE_PATH NODE_OPTIONS PI_CODING_AGENT_DIR
root=$(cd -P -- "$(/usr/bin/dirname -- "$0")" && pwd -P)
fail() { printf '\n%s\n' "$1" >&2; exit 1; }
[ "$(/usr/bin/uname -s)" = Darwin ] || fail 'This package requires an Apple Silicon Mac.'
[ "$(/usr/bin/uname -m)" = arm64 ] || fail 'Use a native Apple Silicon terminal. Intel and Rosetta are unsupported.'
python="$root/engine/python/bin/python3.13"
[ -x "$python" ] && [ -x "$root/engine/node" ] && [ -x "$root/engine/pi-cli" ] &&
  [ -f "$root/app/launch.py" ] && [ -f "$root/CONTENTS.json" ] ||
  fail 'The package is incomplete or lacks execute permissions. Extract the entire zip again with Archive Utility.'
exec "$python" -I -S -B "$root/app/launch.py" "$@"
