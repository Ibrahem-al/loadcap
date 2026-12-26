"""scripts/indexnow.py: only pages that differ from the live site are sent. No network."""
import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location("indexnow", Path(__file__).resolve().parents[2] / "scripts" / "indexnow.py")
indexnow = importlib.util.module_from_spec(spec)
spec.loader.exec_module(indexnow)


def live():
    """The live site as it is after a deploy of site/."""
    pages = {indexnow.ROOT + "sitemap.xml": (indexnow.SITE / "sitemap.xml").read_bytes()}
    for u in indexnow.sitemap(pages[indexnow.ROOT + "sitemap.xml"].decode()):
        pages[u] = (indexnow.SITE / u[len(indexnow.ROOT):] / "index.html").read_bytes()
    return pages


def test_nothing_to_send_after_a_deploy():
    assert indexnow.changed(live().get) == []


def test_new_edited_and_removed_pages():
    pages = live()
    home, new, *_ = indexnow.sitemap(pages[indexnow.ROOT + "sitemap.xml"].decode())
    pages[home] += b"<!-- older -->"
    del pages[new]
    gone = indexnow.ROOT + "gone/"
    pages[indexnow.ROOT + "sitemap.xml"] += ("<loc>%s</loc>" % gone).encode()
    assert indexnow.changed(pages.get) == [home, new, gone]


def test_key_file_is_below_the_folder_of_the_site():
    assert (indexnow.SITE / (indexnow.key() + ".txt")).is_file()
