"""`time` as loadcap/client.py sees it in the client suites, so that a test can replace the client's sleep or clock alone.

time.sleep itself is used by others too, for example by subprocess, which waits for a program in steps of 0.001, 0.002,
0.004 s, ...: a stand-in for the whole process counted those as the client's now and then."""
import time


class ClientTime(object):
    """clock.sleep and clock.monotonic can be replaced; all the rest is `time`."""
    sleep = staticmethod(time.sleep)
    monotonic = staticmethod(time.monotonic)

    def __getattr__(self, name):
        return getattr(time, name)


def of(client):
    """Give a client module a clock of its own -> the clock."""
    client.time = ClientTime()
    return client.time
