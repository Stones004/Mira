import pytest
from mira.assistant import Assistant
from mira.clock import FixedClock
from mira.db import Database


@pytest.fixture
def clock():
    return FixedClock("2026-12-24T11:00:00")  # a Thursday


@pytest.fixture
def db(tmp_path):
    d = Database(tmp_path / "t.db")
    yield d
    d.close()


@pytest.fixture
def a(db, clock):
    return Assistant(db, clock)
