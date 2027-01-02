"""The label that `loadcap run` makes of a command when none was given: `loadcap status`, other agents and bug reports show it."""
import pytest

from loadcap import cli, report, run_cmd


@pytest.fixture(autouse=True)
def elsewhere(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)         # (the .loadcap.json of this repository names some commands)


def label(*cmd, options=()):
    args = cli.build_parser().parse_args(["run", *options, "--", *cmd])
    return run_cmd.Run(args, list(cmd), None).label


@pytest.mark.parametrize("cmd", [
    ("deploy", "--password", "one HIDDEN two", "--fast"), ("deploy", "API_TOKEN=HIDDEN", "--fast"),
    ("load", "postgres://me:HIDDEN@db/shop", "--fast"), ("curl", "-H", "Authorization: Bearer HIDDEN12345", "x.test", "--fast"),
    ("push", "ghp_" + "HIDDEN1" * 5, "--fast"),
    ("push", "hf_" + "HIDDEN" * 5, "--fast"), ("curl", "-u", "me:HIDDEN", "x.test", "--fast"), ("deploy", "--password=one HIDDEN", "--fast"),
    ("sh", "-c", "deploy --token HIDDEN --fast")])
def test_credentials_are_not_in_it(cmd):
    assert "HIDDEN" not in label(*cmd) and "[secret]" in label(*cmd)
    assert label(*cmd).startswith(cmd[0]) and label(*cmd).endswith("--fast")


@pytest.mark.parametrize("cmd", ["npm run build", "pytest tests/unit/test_passwords.py -k login", "./out/release-2026-12-29/gen all",
                                 "./gen.sh --max-key-frames=3 shop:2026-12-29", "python tokenize_corpus_2026.py --out data/keys",
                                 "docker run -u 1000:1000 app", "python -u train.py"])
def test_other_commands_stay_as_they_are(cmd):
    assert label(*cmd.split()) == cmd


def test_a_label_that_was_given_stays():
    assert label("deploy", options=["--label", "token=demo"]) == "token=demo"


@pytest.mark.parametrize("name", ["API_TOKEN=HIDDEN", "curl -H 'Authorization: Bearer HIDDEN12345' x.test"])
def test_why_it_did_not_start_is_told_as_the_label_is(name):
    """(Somebody has quoted the whole command, or put a variable after the `--`.)"""
    why = run_cmd.reason([name, "a"], FileNotFoundError())
    assert why.startswith("command not found: ") and "HIDDEN" not in why and "[secret]" in why
    assert run_cmd.reason(["./gen all"], PermissionError(13, "Permission denied")) == "cannot run ./gen all: Permission denied"


def test_the_report_knows_such_a_label_for_the_command():
    """...and shows paths from the folder of the job, as for every other command."""
    j = {"label": "/work/shop/deploy --password [secret]", "unnamed": True, "cwd": "/work/shop",
         "resume_cmd": "/work/shop/deploy --password HIDDEN"}
    assert report.label_of(j) == "deploy --password [secret]"
