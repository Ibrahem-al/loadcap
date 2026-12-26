#!/usr/bin/env python3
"""Tells search engines that take part in IndexNow (Bing, Yandex, Seznam, Naver and others) which pages changed.

    python scripts/indexnow.py changed > urls.txt    # before a deploy: pages that differ from the live site
    python scripts/indexnow.py submit urls.txt       # after it: send them

Used by .github/workflows/pages.yml, standard library only. https://www.indexnow.org/documentation

The key is not a secret: it is public in site/<key>.txt and only shows that whoever sends the list can also put
files on the site. A key file in a folder is valid for the URLs below that folder, if the request names it as
keyLocation. That is why this works at github.io/loadcap/ without access to the root of the host.
"""
import json
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

SITE = Path(__file__).resolve().parent.parent / "site"
HOST = "ibrahem-al.github.io"
ROOT = "https://%s/loadcap/" % HOST
ENDPOINT = "https://api.indexnow.org/indexnow"


def key():
    """The name of the one key file in site/, which must also be its content."""
    keys = [f.stem for f in SITE.glob("*.txt")
            if re.fullmatch(r"[A-Za-z0-9-]{8,128}", f.stem) and f.read_text(encoding="utf-8").strip() == f.stem]
    if len(keys) != 1:
        raise ValueError("site/ needs exactly one IndexNow key file <key>.txt that contains its own name, found %d" % len(keys))
    return keys[0]


def sitemap(text):
    return re.findall(r"<loc>(.*?)</loc>", text)


def get(url):
    """The bytes at url, or None if there is no such page."""
    req = urllib.request.Request(url, headers={"User-Agent": "indexnow-submit", "Cache-Control": "no-cache"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise


def changed(fetch=get):
    """URLs that are new, different or gone, compared with the live site."""
    new = sitemap((SITE / "sitemap.xml").read_text(encoding="utf-8"))
    urls = [u for u in new if fetch(u) != (SITE / u[len(ROOT):] / "index.html").read_bytes()]
    old = sitemap((fetch(ROOT + "sitemap.xml") or b"").decode("utf-8"))
    return urls + [u for u in old if u not in new and u.startswith(ROOT)]


def submit(urls):
    k = key()
    location = ROOT + k + ".txt"
    for wait in (0, 5, 10, 20, 30):     # a new key file can take a moment to appear
        time.sleep(wait)
        if (get(location) or b"").decode("utf-8", "replace").strip() == k:
            break
    else:
        raise RuntimeError("the key file is not online: " + location)
    body = json.dumps({"host": HOST, "key": k, "keyLocation": location, "urlList": urls}).encode()
    req = urllib.request.Request(ENDPOINT, body, {"Content-Type": "application/json; charset=utf-8",
                                                  "User-Agent": "indexnow-submit"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.status     # 200: received; 202: received, the key is still being checked


def main(argv):
    if argv[:1] == ["changed"]:
        print("\n".join(changed()))
    elif argv[:1] == ["submit"] and len(argv) == 2:
        urls = Path(argv[1]).read_text(encoding="utf-8").split()
        print("\n".join(urls) or "no page changed, nothing to send")
        if urls:
            print("IndexNow answered HTTP %d" % submit(urls))
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
