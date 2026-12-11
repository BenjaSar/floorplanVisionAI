"""A page is stalled once what it shows stops changing for longer than the limit."""

import pytest

from demo.watchdog import Stall


def test_a_changing_value_never_stalls():
    stall = Stall(limit_seconds=60)
    assert not any(stall.seen(f"0:{second:02d}", now=second * 10) for second in range(30))


def test_a_value_unchanged_for_the_limit_stalls():
    stall = Stall(limit_seconds=60)
    assert not stall.seen("5:34", now=0)
    assert not stall.seen("5:34", now=59.9)
    assert stall.seen("5:34", now=60)


def test_a_value_that_cannot_be_read_counts_as_unchanged():
    stall = Stall(limit_seconds=60)
    stall.seen("5:34", now=0)
    assert not stall.seen(None, now=30)
    assert stall.seen(None, now=60)


def test_a_change_restarts_the_clock():
    stall = Stall(limit_seconds=60)
    stall.seen("5:34", now=0)
    stall.seen("5:44", now=50)
    assert not stall.seen("5:44", now=100)
    assert stall.seen("5:44", now=110)


def test_after_a_reset_the_next_value_starts_a_fresh_wait():
    stall = Stall(limit_seconds=60)
    stall.seen("5:34", now=0)
    stall.reset()
    assert not stall.seen("5:34", now=100)
    assert stall.seen("5:34", now=160)


@pytest.mark.parametrize("limit", [0, -1])
def test_a_limit_must_be_positive(limit):
    with pytest.raises(ValueError):
        Stall(limit_seconds=limit)
