# loadcap in a Linux bar: Waybar, Polybar, Executor, Argos

How many jobs run and wait, always in sight. Needs loadcap 0.6.0. All four only look: they never start loadcap and change nothing.

These follow each program's documentation, but have **not been tried** in the bars themselves. The commands were run on macOS.

Use the full path that `command -v loadcap` prints: a bar often doesn't have your shell's `PATH`. If you set `LOADCAP_PORT` or `LOADCAP_URL`
in your shell, put it in front of the command and change the port in the links.

## Waybar

[`loadcap-waybar`](loadcap-waybar) shows the counts. Point at it for the jobs, their places in the queue and, when known, why they wait; click for
the dashboard. If jobs with the same name run in different folders, the tooltip shows enough of each path to tell them apart,
for example `go build in a/web` and `go build in b/web`.

```bash
mkdir -p ~/.config/waybar/scripts && cd ~/.config/waybar/scripts
curl -fLO https://raw.githubusercontent.com/Ibrahem-al/loadcap/main/packaging/integrations/linux-bars/loadcap-waybar
chmod +x loadcap-waybar
./loadcap-waybar --once     # try it: one line of JSON
```

In `~/.config/waybar/config.jsonc`, and `"custom/loadcap"` in one of the `modules-` lists:

```jsonc
"custom/loadcap": {
    "exec": "~/.config/waybar/scripts/loadcap-waybar --quiet",
    "return-type": "json",
    "restart-interval": 60,
    "on-click": "xdg-open http://127.0.0.1:7777"
}
```

- **No `interval`:** the script keeps running and looks every 5 seconds. No `escape` either: it escapes the names itself.
- `--quiet` hides the module while there are no jobs. Without it you see `loadcap idle` or `loadcap off`.
- The names can be up to 30 seconds old, the counts 5.
- It finds `loadcap` in the `PATH` or in `~/.local/bin`. Elsewhere, start it with `PATH=/that/folder:$PATH` in front.

The class is `running`, `waiting`, `paused`, `idle`, `off` or `unknown` (no answer, or loadcap needs a restart
after an update). In `~/.config/waybar/style.css`:

```css
#custom-loadcap.waiting { color: #e5a50a; }
#custom-loadcap.unknown { color: #e01b24; }
```

## Polybar

No script needed. `sed` hides the module while there are no jobs.

```ini
[module/loadcap]
type = custom/script
exec = /full/path/to/loadcap status --line | sed -E 's/^loadcap (idle|off)$//'
interval = 5
click-left = xdg-open http://127.0.0.1:7777 &
```

## GNOME: Executor

In the settings of [Executor](https://extensions.gnome.org/extension/2932/executor/), add this command with an interval of 5 seconds:

```bash
/full/path/to/loadcap status --line
```

## GNOME: Argos

With [Argos](https://github.com/p-e-w/argos) you also get a menu with the jobs. Save this as `~/.config/argos/loadcap.5s+.sh`, with your path
in the second line, and make it executable:

```bash
#!/bin/sh
loadcap=/full/path/to/loadcap
"$loadcap" status --line
echo ---
if [ "$ARGOS_MENU_OPEN" = true ]; then
    "$loadcap" status | sed 's/|/ /g; s/$/ | font=monospace trim=false useMarkup=false unescape=false emojize=false/'
else
    echo "Loading..."
fi
echo ---
echo "Open the dashboard | href=http://127.0.0.1:7777"
```
