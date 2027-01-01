"""Scrubbing for anything that may leave the machine: paths, host names, e-mail addresses, private IPs,
tokens and other secrets (used by the public snapshot and the relay)."""
import getpass
import ipaddress
import json
import os
import re
import socket
import subprocess

# (some for snapshot.py)
from ..credentials import (_AUTH_HEADER_RE, _BEARER_RE, _COOKIE_HEADER_RE, _HEX_RE, _JWT_RE, _KEYVAL_RE, _OPAQUE_RE, _OPTION_RE,  # noqa: F401
    _PREFIX_RE, _URL_ANY_RE, _USERINFO_RE, _USER_OPTION_RE, _WEBHOOK_RE, _opaque, _url_sub)
from .config import HOME


# ---- public-snapshot scrubbing (see Core.scrub)
# (a path can follow a letter of a language that is written without spaces: 保存到/data/x.csv)
_STOP = r"(?:\\ |[^\s'\"),;])"       # one character of a path; "\ " is an escaped space
_ROOTS = (r"(?:(?:/Users|/home|/private|/var/folders|/Volumes|/content/drive|/kaggle|/tmp|/opt)"
          r"|(?<![A-Za-z0-9_.\-])(?:/root|/content|/mnt|/workspace|/var|/etc|/Library|/usr|/Applications|/System|/data|/srv|/nix|/proc)"
          r"|~)/")
# the last component of an unquoted path can hold a space too ("…/final cut.mov"): one or two more
# words are part of the path when they end in a file extension (see _path_sub)
_TAIL = r"(?P<tail>(?: [^\s/'\"),;]+)? [^\s/'\"),;.]+\.[A-Za-z][A-Za-z0-9]{0,4}(?![\w/]))?"
_PATH_RE = re.compile(
    # the first group matches anywhere in a string (as before); the wider second group only where a
    # path starts, so "https://site.org/content/x" is not mistaken for a local path
    r"(?P<path>" + _ROOTS + r"%s*"
    # a path with spaces goes on while the next chunk still contains a slash
    r"(?: %s*/%s*)*)" % (_STOP, _STOP, _STOP) + _TAIL)
# Windows: C:\Users\name\… (also with forward slashes, or with the backslashes doubled as in JSON text),
# continuing across spaces while the next chunk still contains a separator
_WSTOP = r"[^\s'\"),;]"
# (any drive, any folder: D:\data\…, E:/sets/…; not "x://", which is an address)
_WDRIVE = r"(?<![A-Za-z0-9/])[A-Za-z]:(?:\\{1,2}|/(?!/))(?=[^\s\\/'\"),;])"
_WPATH_RE = re.compile(r"(?P<path>%s%s*(?: [^\s'\"),;\\/]*[\\/]%s*)*)" % (_WDRIVE, _WSTOP, _WSTOP)
                       + _TAIL, re.I)
# an app bundle's name usually has spaces ("/Applications/Final Cut Pro.app/Contents/…"): up to its ".app"
# it is one component (scrub() puts a name without spaces in its place before the path rules run)
_APP_RE = re.compile(r"(?<![\w.\-])((?:/System)?/Applications/)[^/\n'\"),;]{1,80}?\.app(?=[/\s'\"),;]|$)")
# a quoted path is one unit up to the closing quote: "/Users/x/My Project/final cut.mov" has spaces in its
# last component, which the rule above cannot follow
_QPATH_RE = re.compile(r"""(["'])(?:%s|%s)(?:(?!\1)[^\n])*\1""" % (_ROOTS, _WDRIVE))
# (it can only start where an address starts: without that, every position of a long word was tried, and
# each try ran to the end of the word: 0.9 s for 20,000 characters)
_EMAIL_RE = re.compile(r"(?<![\w.+-])[\w.+-]+@[\w-]+\.[\w.-]+")
_URL_RE = re.compile(r"(https?://[^\s'\"<>)]+)")
_IP4_RE = re.compile(r"(?<!\d)(?<!\d\.)(?:\d{1,3}\.){3}\d{1,3}(?!\d|\.\d)")     # exactly four octets
_IP6_RE = re.compile(r"(?<![0-9A-Za-z:.])(?:[0-9A-Fa-f]{1,4})?(?::[0-9A-Fa-f]{0,4}){2,7}(?![0-9A-Za-z:])")
_NETS4 = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8",
                                            "169.254.0.0/16", "100.64.0.0/10")]
_NETS6 = [ipaddress.ip_network(n) for n in ("fc00::/7", "fe80::/10", "::1/128")]
# the same without a sign in between, when the value is quoted: password "x", secret 'y'
# (not token: 'the token "[CLS]"' is ordinary text here)
_KEYQUOTE_RE = re.compile(r"(?i)\b(secret|password|passwd)\s+(?:\"[^\"\n]*\"|'[^'\n]*')")
_names = {}


def _path_sub(m):
    """[path] for a path; the words after it go too when they complete a file name with a space in it,
    which is only possible while the path's last component has no extension of its own."""
    tail = m.group("tail") or ""
    last = re.split(r"[\\/]", m.group("path"))[-1]
    return "[path]" if not tail or "." not in last else "[path]" + tail


# Values under these keys (exact names, any case) are never published, whatever they look like.
SECRET_KEYS = {"token", "secret", "password", "passwd", "api_key", "apikey", "key", "auth", "bearer", "cookie", "session",
               # request headers and the usual names of OAuth and cloud credentials
               "authorization", "proxy-authorization", "set-cookie", "x-api-key", "x-auth-token", "api-key",
               "access_token", "refresh_token", "id_token", "auth_token", "client_secret", "private_key", "secret_key",
               "access_key", "credentials", "passphrase"}
_SECRET_ALT = "|".join(sorted((re.escape(k) for k in SECRET_KEYS), key=len, reverse=True))
# such a key with its value inside JSON text: "cookie": "…" (a string, also one cut off before its end) or "key": 123
_SECRET_JSON_RE = re.compile(r'(?i)(\\?"\s*(?:%s)\s*\\?"\s*:\s*)(?!\\?"\[secret\])(?:\\?"(?:[^"\\]|\\.)*(?:"|$)|[^\s,}\]"]+)'
                             % _SECRET_ALT)
# ...and inside the text Python makes of a dict (str({'cookie': 'x'}): single quotes), which is what a
# structured message became before it was redacted as an object (see text)
_SECRET_REPR_RE = re.compile(r"""(?i)('\s*(?:%s)\s*'\s*:\s*)(?!'\[secret\])(?:'(?:[^'\\]|\\.)*(?:'|$)|"(?:[^"\\]|\\.)*(?:"|$)|[^\s,}\]'"]+)"""
                             % _SECRET_ALT)
# ...and, in either spelling, when the value is itself an object or a list: all of it goes (_redact_nested)
_SECRET_NEST_RE = re.compile(r"""(?i)(\\?["']\s*(?:%s)\s*\\?["']\s*:\s*)(?=[\[{])""" % _SECRET_ALT)

def _ip4(m):
    try:
        ip = ipaddress.IPv4Address(m.group(0))
    except ValueError:
        return m.group(0)
    return "[ip]" if any(ip in n for n in _NETS4) else m.group(0)


def _ip6(m):
    try:
        ip = ipaddress.IPv6Address(m.group(0))
    except ValueError:
        return m.group(0)
    return "[ip]" if any(ip in n for n in _NETS6) else m.group(0)


def machine_names(refresh=False):
    """What identifies this Mac and its user in free text: user name -> [user]; host name, local host
    name and Computer Name -> [host]. Looked up again with refresh=True (for every public snapshot:
    the Mac can be renamed while the coordinator runs)."""
    if refresh or not _names:
        names = {"": ""}
        for u in (os.path.basename(HOME), _try(getpass.getuser)):
            # the account name also when it is short: it is only ever replaced as a whole word
            # (scrub_literals). A single letter is left alone: it would replace every "a" in a sentence.
            if u and len(u) >= 2:
                names[u.lower()] = "[user]"
        hosts = [socket.gethostname(), socket.gethostname().split(".")[0]]
        for key in ("ComputerName", "LocalHostName") if os.name != "nt" else ():
            hosts.append(_try(lambda: subprocess.run(["/usr/sbin/scutil", "--get", key], capture_output=True,
                                                     text=True, timeout=3).stdout.strip()))
        for h in hosts:
            if h and len(h) > 2:
                names.setdefault(h.lower(), "[host]")
        _names.clear()
        _names.update(names)
    return {k: v for k, v in _names.items() if k}


def _try(fn):
    try:
        return fn()
    except Exception:
        return None


def redact(v):
    """A copy of a JSON-like value with every value under a credential-like key (SECRET_KEYS, at any
    depth) replaced by "[secret]"."""
    if isinstance(v, dict):
        return {k: ("[secret]" if isinstance(k, str) and k.strip().lower() in SECRET_KEYS else redact(x)) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [redact(x) for x in v]
    return v


def redact_json_text(v):
    """The same for a string that is, or contains, JSON text (values that were turned into text before
    they were redacted on write): "cookie": "abc" -> "cookie": "[secret]"."""
    if '"' not in v:
        return v
    s = v.strip()
    if s[:1] in "{[" and s[-1:] in "}]":
        try:
            parsed = json.loads(s)
        except (ValueError, RecursionError):
            parsed = None
        if isinstance(parsed, (dict, list)):
            clean = redact(parsed)
            if clean != parsed:
                v = json.dumps(clean, default=str)
    return _SECRET_JSON_RE.sub(lambda m: m.group(1) + '"[secret]"', v)


def _close(s, i):
    """Where the object or list that opens at s[i] ends (the index after its closing bracket), quoted
    strings skipped. Text that is cut off before that ends where the text does."""
    depth, quote, n = 0, None, len(s)
    while i < n:
        ch = s[i]
        if quote:
            if ch == "\\":
                i += 1
            elif ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
        elif ch in "[{":
            depth += 1
        elif ch in "]}":
            depth -= 1
            if depth <= 0:
                return i + 1
        i += 1
    return n


def _redact_nested(v):
    """A credential-like key whose value is an object or a list, in JSON text or in Python's repr of a
    dict: the whole value is replaced."""
    out, pos = [], 0
    for m in _SECRET_NEST_RE.finditer(v):
        if m.start() < pos:
            continue
        out.append(v[pos:m.end()])
        out.append("'[secret]'" if "'" in m.group(1) else '"[secret]"')
        pos = _close(v, m.end())
    if not out:
        return v
    out.append(v[pos:])
    return "".join(out)


def redact_repr_text(v):
    """The same for text that is, or contains, Python's repr of a dict or list ({'cookie': 'abc'}): what
    str() made of a structured value before such values were redacted as objects (events, decisions,
    versions and names written by an older version)."""
    if ":" not in v or ("'" not in v and '"' not in v):
        return v
    v = _redact_nested(v)
    return _SECRET_REPR_RE.sub(lambda m: m.group(1) + "'[secret]'", v) if "'" in v else v
