"""The bounded security event log (torqva/access/security_log.py): no secrets, no forged lines, no growth, no flood, safe from many threads."""
import logging
import threading

import pytest

from torqva.access.security_log import LOG_EVERY_S, MAX_RECENT, MAX_SOURCES, SecurityLog


@pytest.fixture()
def log(caplog):
    caplog.set_level(logging.WARNING, logger="torqva.security")
    t = [1000.0]
    s = SecurityLog(clock=lambda: t[0], wall=lambda: 5.0)
    s.t = t
    return s


def test_a_flood_from_one_source_writes_one_line_and_counts_the_rest(log, caplog):
    for _ in range(500):
        log.note("auth_failed", "127.0.0.1", path="/api/torqva/me")
    assert len(caplog.records) == 1
    log.t[0] += LOG_EVERY_S
    log.note("auth_failed", "127.0.0.1", path="/api/torqva/me")
    assert len(caplog.records) == 2 and "499 more" in caplog.records[1].getMessage()
    assert log.snapshot()["totals"] == {"auth_failed": 501}


def test_credentials_and_control_characters_never_reach_the_log(log, caplog):
    log.note("auth_failed", "1.2.3.4\nWARNING forged", token="abc-secret", Authorization="Bearer abc-secret", passphrase="abc-secret", key="abc-secret", path="/x\r\nINFO forged\u2028")
    text = caplog.records[0].getMessage() + repr(log.snapshot())
    assert "abc-secret" not in text
    assert not any(c in caplog.records[0].getMessage() for c in "\r\n\u2028")


def test_memory_is_bounded_whatever_the_sources_are(log):
    for i in range(MAX_SOURCES * 3):
        log.note("host_refused", f"host-{i}" + "x" * 5000, path="y" * 5000)
    assert len(log._seen) == MAX_SOURCES
    s = log.snapshot(recent=10_000)
    assert len(s["recent"]) == MAX_RECENT and max(len(e["path"]) for e in s["recent"]) <= 160
    assert log.snapshot(recent=0)["recent"] == []


def test_the_newest_event_comes_first_and_an_unknown_kind_is_a_programming_error(log):
    log.note("query_refused", "a"); log.note("file_refused", "b")
    assert [e["kind"] for e in log.snapshot()["recent"]] == ["file_refused", "query_refused"]
    with pytest.raises(ValueError):
        log.note("something_else")


def test_no_event_is_lost_between_threads(log):
    ts = [threading.Thread(target=lambda: [log.note("forbidden", "u") for _ in range(400)]) for _ in range(8)]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert log.snapshot()["totals"]["forbidden"] == 3200
