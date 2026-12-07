from src.consumer import accepts
from src.emitter import finished_event, started_event
from src.events import AUDIT_FAILED, AUDIT_FINISHED, AUDIT_STARTED


def test_emitter_uses_declared_event_names():
    assert started_event("r-1")["name"] == AUDIT_STARTED
    assert finished_event("r-1")["name"] == AUDIT_FINISHED


def test_consumer_accepts_every_emitted_event():
    for payload in (started_event("r-2"), finished_event("r-2")):
        assert accepts(payload["name"]) is True


def test_consumer_accepts_failure_event():
    assert accepts(AUDIT_FAILED) is True


def test_consumer_rejects_unknown_event():
    assert accepts("other.event") is False
