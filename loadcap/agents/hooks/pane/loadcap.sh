# loadcap for the pane (pane.tsx): /bin/sh loadcap.sh status --json, in the folder of the session.
# It is looked for as the hook does it, never in the project. Without one: status 127 and "no loadcap".
l=$(. "${0%/*}/../find_loadcap.sh"; printf %s "$l")
[ "$l" ] || { echo "no loadcap"; exit 127; }
# (nor what it starts itself, such as ss, nor a Python module: PATH and PYTHONPATH can name folders of the project)
export PATH="/usr/bin:/bin:/usr/sbin:/sbin:$PATH" PYTHONPATH= PYTHONHOME=
cd "${HOME:-/}" && exec "$l" "$@"
