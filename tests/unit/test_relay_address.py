"""The relay token goes only to the address that the user set up, whatever public_site_url is changed to."""
import asyncio
import json

import pytest

from loadcap import app
from loadcap import core as core_mod
from loadcap.core import Core
from loadcap.db import DB

OWN, OTHER = "https://own.example", "https://other.example"


@pytest.fixture
def sent(tmp_path, monkeypatch):
    db, out = DB(str(tmp_path / "r.db")), []
    monkeypatch.setattr(app, "db", db, raising=False)
    monkeypatch.setattr(app, "core", Core(db), raising=False)
    monkeypatch.setattr(app, "_token_cache", {"v": None, "t": 0})
    monkeypatch.setattr(app, "relay_token", lambda: "t")
    monkeypatch.setattr(app, "http_json", lambda method, url, payload=None, token=None, timeout=20: out.append((url, token)) or {})
    monkeypatch.setattr(core_mod, "USER_CONFIG", {})
    return out


def put(url):
    class Request(object):
        headers = {}

        async def stream(self):
            yield json.dumps({"public_site_url": url}).encode()
    try:
        return asyncio.run(app.r_settings_put(Request())).status_code
    except app.ApiError as e:
        return e.status


def publish():
    return asyncio.run(app.publish_now())


@pytest.mark.parametrize("used", [True, False])
def test_the_token_stays_with_its_address(sent, used):
    assert put(OWN) == 200
    assert not used or publish()["ok"]
    assert [put(OTHER), put(""), put(OTHER), put(OWN + "/")] == [403, 200, 403, 200]
    assert publish()["ok"]
    assert sent and all(url.startswith(OWN + "/") for url, _ in sent)


def test_a_new_or_missing_token_changes_nothing(sent, monkeypatch):
    put(OWN)
    publish()
    for token in (None, "new"):
        monkeypatch.setattr(app, "relay_token", lambda: token)
        assert put(OTHER) == 403


def test_an_address_that_got_there_another_way_gets_no_token(sent):
    put(OWN)
    publish()
    del sent[:]
    app.core.update_settings({"public_site_url": OTHER})
    res = publish()
    assert res["status"] == 403 and "relay_url" in res["error"]
    app.core.relay_dirty.add("j_1")
    assert asyncio.run(app.relay_push()) is False
    assert sent == []


@pytest.mark.parametrize("used", [True, False])
def test_the_user_can_move_it(sent, monkeypatch, used):
    put(OWN)
    publish()
    monkeypatch.setattr(core_mod, "USER_CONFIG", {"relay_url": OTHER + "/"})
    assert put(OTHER) == 200 and (not used or publish()["ok"])
    monkeypatch.setattr(core_mod, "USER_CONFIG", {})
    assert put(OWN) == 403 and publish()["ok"]
    assert sent[-1] == (OTHER + "/api/snapshot", "t")


def test_without_a_token_the_address_is_free(sent, monkeypatch):
    monkeypatch.setattr(app, "relay_token", lambda: None)
    assert [put(OWN), put(OTHER)] == [200, 200]
    assert publish()["status"] == 400 and sent == []
