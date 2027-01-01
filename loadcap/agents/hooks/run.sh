
# The plugin's hook starts here: /bin/sh run.sh pre_tool_use.py claude|codex, or: run.sh gemini.py
# Gemini CLI's MCP server too, in the extension's folder: run.sh mcp <folder of the project>
#
# Which python3? The agent runs its hooks outside the sandbox it puts around commands, and PATH often begins with a
# project's own .venv/bin, where a command inside the sandbox can write. So the system's folders come first, and from PATH
# only a folder that is neither in the project (the current folder, or the Git repository around it) nor a temporary one. When
# the project is the home folder itself, its folders count, since pyenv and conda are there, but no .venv, venv or node_modules.
# The files for other agents (other_agents.py: FILES) look for loadcap in the same way.
# Fails open: no Python, no output, exit status 0.
hooks=${0%/*}
script=$1
[ $# -gt 0 ] && shift
case $script in
    pre_tool_use.py | gemini.py) [ -f "$hooks/$script" ] || exit 0 ;;
    mcp) ;;
    *) exit 0 ;;
esac

try() {
    [ -x "$1/python3" ] || return
    # (without Apple's command line tools, this one would only open a window that offers them)
    [ "$1" = /usr/bin ] && [ -x /usr/bin/xcode-select ] && ! /usr/bin/xcode-select -p >/dev/null 2>&1 && return
    if [ "$script" = mcp ]; then            # (it needs 3.9; an old system may have a newer one in PATH)
        "$1/python3" -S -E -c 'import sys; sys.exit(sys.version_info < (3, 9))' 2>/dev/null || return
        exec "$1/python3" -E -B -m loadcap.mcp_server
    fi
    exec "$1/python3" -S -E -B "$hooks/$script" "$agent" 2>/dev/null
}

agent=${1:-}
for dir in /opt/homebrew/bin /usr/local/bin /usr/bin; do try "$dir"; done

p=$(pwd -P)
[ "$script" = mcp ] && { p=$(cd "$agent" 2>/dev/null && pwd -P) || p=/-; }
h=$(cd "${HOME:-/}" && pwd -P); d=$p; while [ "$d" ] && [ "$d" != "$h" ]; do [ -e "$d/.git" ] && p=$d; d=${d%/*}; done
n=; case $h/ in "$p"/*) p=/- n=home ;; esac
t=$(cd "${TMPDIR:-/tmp}" 2>/dev/null && pwd -P || echo /tmp)
set -f
IFS=:
for dir in $PATH; do
    case $dir in /*) dir=$(cd "$dir" 2>/dev/null && pwd -P) || continue ;; *) continue ;; esac
    case $dir/ in "$p"/* | "$t"/* | /tmp/* | /var/tmp/* | /private/tmp/* | /private/var/tmp/* | /private/var/folders/* | /dev/shm/*) continue ;; esac
    # (the same folder written with other capitals, which macOS takes too)
    d=$dir; while [ "$d" ] && ! [ "$d" -ef "$p" ]; do d=${d%/*}; done; [ "$d" ] && continue
    case $n$dir/ in home*/.venv/bin/ | home*/venv/bin/ | home*/node_modules/.bin/) continue ;; esac
    try "$dir"
done
[ "$script" = mcp ] && echo "loadcap: no python3 (3.9 or newer) in the system's folders or in PATH outside of the project" >&2
exit 0
