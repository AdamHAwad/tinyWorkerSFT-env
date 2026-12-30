#!/bin/sh
# No package manager, personal profile or interpreter lookup.
set -eu
umask 077
PATH=/usr/bin:/bin
export PATH
unset CDPATH PYTHONPATH PYTHONHOME NODE_PATH NODE_OPTIONS PI_CODING_AGENT_DIR
root=$(cd -P -- "$(dirname -- "$0")" && pwd -P)
fail() { printf '%s\n' "$1" >&2; exit 1; }
[ "$(uname -s)" = Linux ] && [ "$(uname -m)" = "@ARCH@" ] || fail 'Use the Linux package matching this processor.'
python="$root/engine/python/bin/python3.13"
[ -x "$python" ] && [ -x "$root/engine/node" ] && [ -f "$root/app/launch.py" ] &&
  [ -f "$root/CONTENTS.json" ] || fail 'Extract the complete Linux archive with tar -xzf and check executable permissions.'
exec "$python" -I -S -B -X utf8 "$root/app/launch.py" "$@"
