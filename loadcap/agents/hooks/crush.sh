# loadcap for Crush: heavy commands wait for their turn. Save as ~/.config/crush/plugins/loadcap.sh
# https://github.com/Ibrahem-al/loadcap/blob/main/docs/works-with.md#crush
#
# The loadcap that an installer put into its usual folder, else the one in PATH: but none from the project (the Git repository
# around the current folder) or a temporary folder, where a command of the agent may have put it. Without a repository
# around it, or when that is the home folder itself, no .venv, venv or node_modules counts.
hook add PreToolUse --name loadcap --matcher '^bash$' --timeout 10 --command '
@FIND@
export PATH="$PATH:$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/opt/local/bin" PYTHONPATH= PYTHONHOME=
"$l" hook crush 2>/dev/null
exit 0'
