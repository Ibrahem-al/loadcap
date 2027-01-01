l=$(PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/opt/local/bin"; command -v loadcap) || {
    p=$(cd "${CURSOR_PROJECT_DIR:-.}" && pwd -P); h=$(cd "${HOME:-/}" && pwd -P); t=$(cd "${TMPDIR:-/tmp}" 2>/dev/null && pwd -P || echo /tmp)
    n=home; d=$p; while [ "$d" ] && [ "$d" != "$h" ]; do [ -e "$d/.git" ] && p=$d n=; d=${d%/*}; done
    case $h/ in "$p"/*) p=/- n=home ;; esac
    set -f; IFS=:
    for d in $PATH; do
        case $d in /*) d=$(cd "$d" 2>/dev/null && pwd -P) || continue ;; *) continue ;; esac
        case $d/ in "$p"/* | "$t"/* | /tmp/* | /var/tmp/* | /private/tmp/* | /private/var/tmp/* | /private/var/folders/* | /dev/shm/*) continue ;; esac
        e=$d; while [ "$e" ] && ! [ "$e" -ef "$p" ]; do e=${e%/*}; done; [ "$e" ] && continue
        case $n$d/ in home*/.venv/bin/ | home*/venv/bin/ | home*/node_modules/.bin/) continue ;; esac
        [ -f "$d/loadcap" ] && [ -x "$d/loadcap" ] && l=$d/loadcap && break
    done
    unset IFS; set +f; [ "$l" ] || exit 0
}
