"""Cancel before the wrapper has heard that it may start the command."""
# ruff: noqa: F811 (imported fixtures)
from test_run_retry import run, runs, world  # noqa: F401 (fixtures)


def test_cancel_survives_a_lost_job_reply(world, run):
    world.free()
    create = world.core.create_job
    jobs = []

    def lose_first_reply(body):
        reply = create(body)
        jobs.append(reply["job_id"])
        if len(jobs) == 1:
            world.core.cancel(jobs[0])
            raise ConnectionResetError()
        return reply

    world.core.create_job = lose_first_reply
    assert run("--strict")[:2] == (1, 0)
    assert len(world.mine()) == 1


def test_cancel_before_the_grant_reply_prevents_launch(world, run):
    world.free()
    request = world.core.request_lease

    def cancel_before_reply(body):
        reply = request(body)
        assert reply["status"] == "granted"
        world.core.cancel(body["job_id"])
        return reply

    world.core.request_lease = cancel_before_reply
    assert run("--strict")[:2] == (1, 0)
