"""Paths in public text when the account or the machine is called like a folder that paths begin with."""
import subprocess

import pytest

from loadcap import system
from loadcap.core import scrub
from loadcap.core.snapshot import SnapshotMixin


class NoTokens:
    def q(self, sql):
        return []


class Snapshot(SnapshotMixin):
    hostname = "mac.local"
    rdb = NoTokens()

    def __init__(self):
        self._lit, self.secrets = None, {"publish-token"}


@pytest.fixture
def snapshot(monkeypatch):
    def make(**names):
        monkeypatch.setattr(scrub, "_names", dict({"": ""}, **names))
        return Snapshot()
    return make


@pytest.mark.parametrize("name, path", [
    ("root", "/root/project/secret.csv"), ("home", "/home/project/secret.csv"), ("data", "/data/secret run/a.csv"),
    ("users", "/Users/project/secret.csv"), ("tmp", "/private/tmp/secret.csv"), ("d", "D:\\data\\secret.csv")])
@pytest.mark.parametrize("what", ["[user]", "[host]"])
def test_a_name_from_a_path_does_not_hide_the_path(snapshot, name, path, what):
    s = snapshot(**{name: what})
    assert s.scrub("wrote %s now" % path) == "wrote [path] now"
    assert s.scrub("wrote '%s' now" % path) == "wrote '[path]' now"


def test_names_and_tokens_outside_a_path(snapshot):
    s = snapshot(root="[user]", studio="[host]")
    assert s.scrub("Root on studio, /root/a and roots, token publish-token") == \
        "[user] on [host], [path] and roots, token [secret]"
    assert s.scrub("mail root@studio.example.com") == "mail [email]"
    assert s.scrub("https://studio:7777/x?token=publish-token") == "https://[host]:7777/x?token=[secret]"


@pytest.mark.parametrize("command, public", [
    ("psql postgres://app:S3cretPw@localhost:5432/app", "psql postgres://[secret]@localhost:5432/app"),
    ("mysqlsh mysql://app:p@S3cretPw@db/shop a@b", "mysqlsh mysql://[secret]@db/shop a@b"),
    ("curl https://app:p@S3cretPw@example.com/a@b", "curl https://[secret]@example.com/a@b"),
    ("redis-cli -u redis://:S3cretPw@redis:6379/0", "redis-cli -u redis://[secret]@redis:6379/0"),
    ("deploy --db-password S3cretPw --token 'S3cret Pw' --fast", "deploy --db-password [secret] --token [secret] --fast"),
    ("curl -u admin:S3cretPw https://example.com", "curl -u admin:[secret] https://example.com"),
    ("env AWS_SECRET_ACCESS_KEY=S3cret/Pw DB_PASS=S3cretPw make", "env AWS_SECRET_ACCESS_KEY=[secret] DB_PASS=[secret] make"),
    ("x glpat-S3cretPwS3cretPw12", "x [secret]"), ("x npm_" + "S3cretPw12" * 4, "x [secret]"),
    ("x pypi-" + "S3cret-Pw1" * 6, "x [secret]")])
def test_credentials_in_a_command(snapshot, command, public):
    assert snapshot().scrub(command) == public


@pytest.mark.parametrize("command", [
    "docker run -u 1000:1000 --rm app", "python -u train.py --max-tokens 512 --tokenizer gpt2", "make test pass=3 fail=0",
    "first pass: loss 0.3", "npm_config_registry_of_the_company=x npm run build", "pypi-publish-of-the-package",
    "git clone https://github.com/a/b", "deploy --token --fast"])
def test_what_only_looks_like_a_credential_stays(snapshot, command):
    assert snapshot().scrub(command) == command


def test_a_path_right_after_chinese_text(snapshot):
    assert snapshot().scrub("日志保存到/data/客户/a.csv") == "日志保存到[path]"
    assert snapshot().scrub("https://site.org/content/x and a/data/x") == "https://site.org/content/x and a/data/x"


def test_a_windows_command_is_split_as_it_was_joined():
    """Else its label isn't recognized as the command line, and would be published."""
    for cmd in (["a"], [r"C:\Program Files\x.exe", r"--dir=C:\a b" + "\\", 'say "hi"', "", "\\\\"], ["mysql", "-pSECRET", r"\\host\share"]):
        assert system._windows_words(subprocess.list2cmdline(cmd)) == cmd
