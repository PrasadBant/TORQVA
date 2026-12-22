"""Sharing the interpreter between long pure-Python work and requests.

A thread that computes in pure Python keeps the interpreter for one switch interval (5 ms by default) each time a request thread needs it, and one request
needs it many times: a STOP sent during a cold model fit waited more than a second. ``short_turns`` shortens the interval only while such work runs. It is not
the permanent setting on purpose: with 32 or more busy request threads the short interval doubled the p95 latency (scripts/testing/reliability/stress.py).
"""
from __future__ import annotations

import sys
import threading
from contextlib import contextmanager
from typing import Iterator

SHORT_S = 0.0005
_mu = threading.Lock()
_active = 0
_normal = 0.005


@contextmanager
def short_turns() -> Iterator[None]:
    global _active, _normal
    with _mu:
        if _active == 0:
            _normal = sys.getswitchinterval()
            sys.setswitchinterval(min(SHORT_S, _normal))
        _active += 1
    try:
        yield
    finally:
        with _mu:
            _active -= 1
            if _active == 0:
                sys.setswitchinterval(_normal)
