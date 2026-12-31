#!/bin/sh
# Installs loadcap for all users of a dev container: in a folder of its own, with a link in /usr/local/bin. Runs as root while the image is built.
set -e

VERSION=${VERSION:-latest}
fail() { echo "loadcap feature: $*" >&2; exit 1; }
[ "$(id -u)" = 0 ] || fail "install.sh has to run as root"

# Python 3.9 or newer that can make a virtual environment with pip in it (Debian and Ubuntu ship that part on its own)
python_ok() { command -v python3 >/dev/null && python3 -c 'import sys, venv, ensurepip; sys.exit(sys.version_info < (3, 9))' 2>/dev/null; }

if ! python_ok; then
    if command -v apt-get >/dev/null; then
        apt-get update -y
        DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends python3 python3-venv ca-certificates
        rm -rf /var/lib/apt/lists/*
    elif command -v apk >/dev/null; then
        apk add --no-cache python3 py3-pip ca-certificates
    elif command -v dnf >/dev/null; then
        dnf install -y python3 && dnf clean all
    fi
    python_ok || fail "it needs Python 3.9 or newer with venv. Add the feature ghcr.io/devcontainers/features/python, or install it in your image"
fi

case $VERSION in
    latest)     # GitHub sends this address on to .../releases/tag/v<newest>
        ref=$(python3 -c 'import urllib.request as u; print(u.urlopen("https://github.com/Ibrahem-al/loadcap/releases/latest", timeout=60).url.split("/tag/")[1])') ||
            fail "couldn't find out the newest release. Is github.com reachable? Else name one, for example \"version\": \"0.7.1\"" ;;
    [0-9]*.*) ref=v$VERSION ;;
    *) ref=$VERSION ;;          # (a tag, a branch or a commit)
esac

at=/usr/local/lib/loadcap
python3 -m venv --clear "$at"      # (--clear: a second install, with another version, replaces the first)
"$at/bin/pip" install --no-cache-dir --disable-pip-version-check -q "https://github.com/Ibrahem-al/loadcap/archive/$ref.tar.gz"
mkdir -p /usr/local/bin
ln -sf "$at/bin/loadcap" /usr/local/bin/loadcap

# The data folder belongs to the user of the container. (Else Docker makes it, for root, when `run` in it is a mount.)
user=${_REMOTE_USER:-root}
home=${_REMOTE_USER_HOME:-}
if [ -n "$home" ] && [ -d "$home" ] && [ ! -e "$home/.loadcap" ]; then
    mkdir -m 700 "$home/.loadcap"
    chown "$user:$(id -g "$user")" "$home/.loadcap"
fi

loadcap --version
