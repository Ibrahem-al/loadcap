"""The credentials that can be told by their shape, and a command line without them.

`loadcap run` needs this for the label of a command (run_cmd.py: shown), before anything else has happened. So it is no part of core/,
whose first import loads the whole coordinator: that took 12 ms, for every command with a longer word that has a digit in it.
core/scrub.py has the rest of the rules, for what leaves the machine."""
import re
import urllib.parse

# a webhook address is a credential: whoever has it can post
_WEBHOOK_RE = re.compile(r"(?i)https://(?:hooks\.slack\.com/(?:services|workflows|triggers)"
                         r"|(?:[\w-]+\.)?discord(?:app)?\.com/api/webhooks)/[^\s'\"<>)]+")
# Link parameters that carry a credential (signed storage links: S3, Google Cloud, Azure SAS, CloudFront; OAuth
# codes and tokens; plain keys and passwords): their values never leave the Mac. Names compared case-insensitively;
# X-Amz-* and X-Goog-* by prefix. A parameter whose value is an opaque token goes too, whatever its name.
_URL_SECRET_PARAMS = {"sig", "signature", "token", "access_token", "key", "apikey", "api_key", "auth", "policy",
                      "key-pair-id", "se", "sp", "sv", "sr", "skoid", "sktid", "code", "password", "secret"}
_URL_SECRET_PREFIXES = ("x-amz-", "x-goog-")
_URL_ANY_RE = re.compile(r"(?i)\bhttps?://[^\s'\"<>)]+")
_URL_USERINFO_RE = re.compile(r"(?i)^(https?://)[^/?#\s]+@")
# an opaque token: 32 or more letters, digits, "-" and "_" in one piece (see _opaque)
_OPAQUE_RE = re.compile(r"(?<![A-Za-z0-9_\-])[A-Za-z0-9_\-]{32,}(?![A-Za-z0-9_\-])")
_WORDY_RE = re.compile(r"[a-z]{6}")
_BEARER_RE = re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._~+/=-]{8,}")
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}(?:\.[A-Za-z0-9_-]*)?")
# (npm_ and pypi- stricter than the others: npm_config_registry and pypi-publish-… are ordinary names)
_PREFIX_RE = re.compile(r"\b(?:(?:sk|pk|ghp|gho|ghs|ghu|ghr|github_pat|glpat|hf|xox[abprs]|AKIA|AIza)[-_A-Za-z0-9]{12,}"
                        r"|npm_[A-Za-z0-9]{30,}|pypi-[-_A-Za-z0-9]{40,})")
_KEYVAL_RE = re.compile(r"(?i)(token|secret|password|passwd|passphrase|(?:api|access|private)[_-]?key|[_-]pass(?==))[\"']?\s*[=:]\s*(?!\[secret\])(?:\"[^\"]*\"|'[^']*'|\S+)")
# credentials as they stand in a command: --db-password x, -u name:x (not the numbers of `docker run -u 1000:1000`), and
# postgres://name:x@host, any scheme (its length is limited, or a long word would be tried from each of its parts)
_OPTION_RE = re.compile(r"(?i)((?:^|\s)--?[\w-]*(?:token|secret|password|passwd|passphrase|(?:api|access|private)[_-]?key|-pass)\s+)"
                        r"(?!-|\[secret\])(?:\"[^\"\n]*\"|'[^'\n]*'|\S+)")
_USER_OPTION_RE = re.compile(r"((?:^|\s)(?:-u|--user|--proxy-user)[\s=]+[\"']?(?!\d+:\d)[^\s:\"'/]+:)(?!//)[^\s\"']+")
_USERINFO_RE = re.compile(r"(?i)\b([a-z][a-z0-9+.-]{0,30}://)[^/?#\s]+@")          # (a password can hold an @)
_HEX_RE = re.compile(r"(?<![0-9A-Za-z])[0-9a-fA-F]{32,}(?![0-9A-Za-z])")
# request headers quoted in a line of text: "Authorization: Basic …" (the scheme and what follows it), and a
# Cookie / Set-Cookie header to the end of its line (it holds several pairs)
_AUTH_HEADER_RE = re.compile(r"(?i)\b((?:proxy-)?authorization)[\"']?\s*[:=]\s*[\"']?(?:(?:basic|bearer|digest|token|negotiate|apikey)\s+)?"
                             r"(?!\[secret\])[^\s\"',;}\]]+")
_COOKIE_HEADER_RE = re.compile(r"(?i)\b((?:set-)?cookie)\s*:\s*(?!\s*\[secret\])[^\r\n\"'}]+")


def _url_param_secret(name, value):
    try:
        name, value = urllib.parse.unquote(name).strip().lower(), urllib.parse.unquote(value)
    except Exception:
        return True
    if name in _URL_SECRET_PARAMS or name.startswith(_URL_SECRET_PREFIXES):
        return True
    return bool(value) and bool(_OPAQUE_RE.fullmatch(value)) and _opaque(_OPAQUE_RE.fullmatch(value)) == "[secret]"


def _url_params(part, fragment=False):
    """The query (or fragment) of a link with every credential-bearing parameter's value replaced by
    [secret]; everything else exactly as it was (nothing is decoded or encoded again). A fragment that is
    no list of parameters (an anchor) is left alone."""
    if fragment and "=" not in part:
        return part
    out = []
    for piece in part.split("&"):
        if "=" in piece:
            name, value = piece.split("=", 1)
            out.append(name + "=[secret]" if value and _url_param_secret(name, value) else piece)
        else:
            out.append("[secret]" if piece and _url_param_secret("", piece) else piece)
    return "&".join(out)


def _url_sub(m):
    """One web address in public text: its host and path are kept; credentials in it are not (a user and
    password before the host, and the parameters that carry one, see _URL_SECRET_PARAMS)."""
    u = m.group(0)
    tail = re.search(r"[.,;:!?]+$", u)          # (the end of a sentence is not part of the address)
    end = u[tail.start():] if tail else ""
    u = u[:tail.start()] if tail else u
    u = _URL_USERINFO_RE.sub(r"\1[secret]@", u)
    frag = ""
    if "#" in u:
        u, frag = u.split("#", 1)
        frag = "#" + _url_params(frag, fragment=True)
    if "?" in u:
        base, query = u.split("?", 1)
        u = base + "?" + _url_params(query)
    return u + frag + end


def _opaque(m):
    """Conservative on purpose: only a piece that mixes upper case, lower case and digits, and that does
    not read like a name (six lower-case letters in a row: "ResNet50-ImageNet-finetuned…"). A random
    token of 32 characters has such a run about one time in ten, so some get through."""
    s = m.group(0)
    if any(c.isupper() for c in s) and any(c.islower() for c in s) and any(c.isdigit() for c in s) and not _WORDY_RE.search(s):
        return "[secret]"
    return s


_SECRET_NAME = r"[\w-]*(?:token|secret|passw(?:or)?d|passphrase|api[_-]?key|access[_-]?key|private[_-]?key|credentials?|auth)[\w-]*"
_SECRET_OPTION = re.compile(r"(?i)--?%s$" % _SECRET_NAME)
_SECRET_WORD = re.compile(r"(?i)(--?%s=)." % _SECRET_NAME)         # (one argument: what comes after a space belongs to the value too)
_SECRET_VALUE = re.compile(r"(?i)((?:^|\s|--?)%s=)\S+" % _SECRET_NAME)

_SCRUB = ((_USERINFO_RE, r"\1[secret]@"), (_WEBHOOK_RE, "[secret]"), (_URL_ANY_RE, _url_sub),
          (_AUTH_HEADER_RE, r"\1: [secret]"), (_COOKIE_HEADER_RE, r"\1: [secret]"), (_BEARER_RE, r"\1 [secret]"),
          (_JWT_RE, "[secret]"), (_PREFIX_RE, "[secret]"), (_HEX_RE, "[secret]"), (_KEYVAL_RE, r"\1=[secret]"),
          (_OPTION_RE, r"\1[secret]"), (_USER_OPTION_RE, r"\1[secret]"), (_OPAQUE_RE, _opaque))


def without_credentials(words, quote=str):
    out, secret = [], False
    for w in words:
        value = _SECRET_WORD.match(w)
        out.append("[secret]" if secret and not w.startswith("-") else value.group(1) + "[secret]" if value else quote(w))
        secret = bool(_SECRET_OPTION.match(w))
    text = _SECRET_VALUE.sub(r"\1[secret]", " ".join(out))
    for rule, instead in _SCRUB:
        text = rule.sub(instead, text)
    return _printable(text)


def _printable(text):
    """(Nothing in it may steer the terminal.)"""
    return "".join(c if c.isprintable() else "?" for c in text)
