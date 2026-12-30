#!/bin/sh
# Claude Code hook: at most $ALA_MAX_AGENTS subagents per task (plan S6). Plain sh: it runs in every
# language image. "take" (PreToolUse of Agent) reserves a place or refuses; "release" (PostToolUseFailure)
# gives the place back when the subagent did not start, e.g. because too many were running at once.
dir=${ALA_STATE_DIR:-/state}/agents
max=${ALA_MAX_AGENTS:-10}
# Quotes inside JSON strings are escaped, so this pattern only matches the real key.
id=$(sed -n 's/.*"tool_use_id":"\([A-Za-z0-9_-]*\)".*/\1/p' | head -n 1)
[ -n "$id" ] || id=unknown-$$
mkdir -p "$dir"
if [ "$1" = release ]; then
  rm -f "$dir/$id"
  exit 0
fi
# Several calls of one answer run this at the same moment: one at a time from here.
tries=0
until mkdir "$dir/.lock" 2>/dev/null; do
  tries=$((tries + 1))
  [ "$tries" -ge 50 ] && rmdir "$dir/.lock" 2>/dev/null # left behind by a killed hook
  sleep 0.1
done
trap 'rmdir "$dir/.lock" 2>/dev/null' EXIT
if [ "$(ls "$dir" | wc -l)" -ge "$max" ]; then
  echo "This task may use $max subagents in total and has used them all. Do the rest yourself." >&2
  exit 2
fi
: > "$dir/$id"
