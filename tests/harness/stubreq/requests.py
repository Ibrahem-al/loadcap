# Stub: any HTTP call through `requests` aborts the process (proves whether a test would send a request).
import sys
def _abort(*a, **k):
    sys.stderr.write("STUB-REQUESTS: request attempted: %r\n" % (a[:2],)); sys.stderr.flush(); import os; os._exit(99)
request = get = post = put = delete = _abort
class Session(object):
    def __getattr__(self, n): return _abort
