#!/bin/sh
# unless-passed COMMAND ...: runs a command, unless it has already passed on exactly these files.
# Wherever something here goes wrong, the command simply runs.
top=$(git rev-parse --show-toplevel) || exec "$@"
objects=$(git rev-parse --path-format=absolute --git-path objects)
index=$(git rev-parse --path-format=absolute --git-path index)
passed=$(git rev-parse --absolute-git-dir)/passed
mkdir -p "$passed" || exec "$@"

files() (   # one number for all files that Git doesn't ignore, committed or not
  tmp=$(mktemp -d "${TMPDIR:-/tmp}/files.XXXXXX") || exit
  trap 'rm -rf "$tmp"' EXIT
  cp -p "$index" "$tmp/index" 2>/dev/null     # without -p, Git can miss an edit
  export GIT_INDEX_FILE="$tmp/index" GIT_OBJECT_DIRECTORY="$tmp" GIT_ALTERNATE_OBJECT_DIRECTORIES="$objects"
  cd "$top" && git -c core.fsmonitor=false add -A 2>/dev/null && git write-tree
)

before=$(files) || exec "$@"
key=$(printf '%s\n' "$before" "$(git rev-parse --show-prefix)" "$(uname -sm)" "$PASSED_ALSO" "$@" | git hash-object --stdin)
if [ -s "$passed/$key" ]; then
  echo "unless-passed: passed on these files $(cat "$passed/$key"), not run again: $*"
  exit 0
fi
"$@" || exit
if [ "$(files)" = "$before" ]; then
  date '+on %Y-%m-%d at %H:%M' > "$passed/$key"
else
  echo "unless-passed: files changed during the run, so this pass is not kept" >&2
fi
exit 0
