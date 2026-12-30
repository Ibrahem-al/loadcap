"""The training client (loadcap/client.py): which checkpoints it keeps and which it goes on from."""
import itertools
import json
import os
import time

import pytest

from loadcap import client


@pytest.fixture
def training(tmp_path, monkeypatch):
    """A training in one folder. Each call is the command entered once more."""
    for k in [k for k in os.environ if k.startswith("LOADCAP_")]:
        monkeypatch.delenv(k)
    clock = itertools.count(time.time())        # (a second later each time: no two saves at once on a fast machine)
    monkeypatch.setattr(client, "_now", lambda: next(clock))
    started = []

    def start(**kw):
        ctl = client.Controller(**dict({"label": "demo", "checkpoint_dir": str(tmp_path / "ckpt"), "offline": True}, **kw))
        started.append(ctl)
        return ctl
    yield start
    for ctl in started:
        ctl._stop.set()
        ctl._restore_sigterm()


def train(ctl, state, epochs, metric=None):
    for _ in range(epochs):
        for _ in range(10):
            ctl.step(state)
        ctl.epoch_end(state, metric=metric)


def names(ctl):
    return [os.path.basename(p) for p in ctl.checkpoints()]


def best_step(ctl):
    with open(os.path.join(ctl.dir, "best.pt.json")) as f:
        return json.load(f)["step"]


def test_a_validation_value_that_is_no_number_is_never_the_best(training):
    ctl, state = training(), {"step": 0}
    train(ctl, state, 1, metric=float("nan"))
    assert ctl.best is None
    train(ctl, state, 1, metric=0.5)
    assert best_step(ctl) == 20
    train(ctl, state, 1, metric=float("nan"))
    assert (ctl.best, best_step(ctl)) == (0.5, 20)


def test_a_best_that_is_no_number_in_an_older_checkpoint_is_replaced(training):
    ctl, state = training(), {"step": 0}
    ctl.best = float("nan")
    train(ctl, state, 1)
    again, state = training(), {"step": 0}
    assert again.restore(state)
    train(again, state, 1, metric=0.5)
    assert (again.best, best_step(again)) == (0.5, 20)


def test_a_training_from_the_start_in_the_same_folder_keeps_its_own_checkpoints(training):
    first, state = training(), {"step": 0}
    train(first, state, 4)
    first.finish(state)
    second, state = training(), {"step": 0, "of": "second"}         # (restore() isn't called)
    train(second, state, 1)
    assert "ckpt-10.pt" in names(second)
    train(second, state, 1)
    assert names(second) == ["ckpt-30.pt", "ckpt-40.pt", "ckpt-10.pt", "ckpt-20.pt"]     # (the first one's aren't lost either)
    third, state = training(), {"step": 0}                          # the second one crashed
    assert third.restore(state)
    assert (state["step"], state["of"]) == (20, "second")
    train(third, state, 3)
    assert names(third) == ["ckpt-40.pt", "ckpt-50.pt"]


def test_checkpoints_that_do_not_say_when_they_were_saved_are_ordered_by_step(training):
    ctl, state = training(keep=3), {"step": 0}
    train(ctl, state, 3)
    for p in ctl.checkpoints()[:2]:         # (an older client.py wrote them)
        with open(p + ".json") as f:
            sc = json.load(f)
        sc.pop("saved_at", None)
        with open(p + ".json", "w") as f:
            json.dump(sc, f)
    assert names(ctl) == ["ckpt-10.pt", "ckpt-20.pt", "ckpt-30.pt"]


def test_a_checkpoint_whose_process_was_killed_before_its_sidecar_is_the_newest(training):
    ctl, state = training(), {"step": 0}
    train(ctl, state, 2)
    last = ctl.checkpoints()[-1]
    os.unlink(last + ".json")
    os.utime(last, (client._now(),) * 2)
    again, state = training(), {"step": 0}
    assert again.restore(state) and state["step"] == 20
