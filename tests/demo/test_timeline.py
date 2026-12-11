"""Cutting a recording to its limit: real time around a wait sped up just enough."""

import pytest

from demo.timeline import DoesNotFit, Marks, plan

LIMIT = 180


def test_a_short_wait_is_not_sped_up():
    cut = plan(Marks(wait_start=30, wait_end=60, end=90), LIMIT)
    assert cut.speed == 1 and cut.duration == 90


def test_a_long_wait_is_sped_up_by_the_smallest_whole_factor_that_fits():
    # 90 s real time leaves 90 s for a 40-minute wait: 2400 / 90 = 26.7 -> x27.
    cut = plan(Marks(wait_start=30, wait_end=2430, end=2490), LIMIT)
    assert cut.speed == 27 and cut.duration <= LIMIT
    assert 90 + 2400 / (cut.speed - 1) > LIMIT  # one slower would not fit


def test_a_wait_that_divides_exactly_lands_on_the_limit():
    cut = plan(Marks(wait_start=40, wait_end=940, end=990), LIMIT)
    assert cut.speed == 10 and cut.duration == LIMIT


@pytest.mark.parametrize("wait", [1, 59, 600, 2399, 2400, 7200, 36000])
def test_the_cut_never_exceeds_the_limit(wait):
    cut = plan(Marks(wait_start=45, wait_end=45 + wait, end=45 + wait + 60), LIMIT)
    assert cut.duration <= LIMIT


@pytest.mark.parametrize("before, after", [(120, 60), (100, 100)])
def test_real_time_parts_that_fill_the_limit_cannot_be_cut(before, after):
    with pytest.raises(DoesNotFit):
        plan(Marks(wait_start=before, wait_end=before + 600, end=before + 600 + after), LIMIT)


@pytest.mark.parametrize("marks", [
    dict(wait_start=-1, wait_end=10, end=20),
    dict(wait_start=10, wait_end=5, end=20),
    dict(wait_start=5, wait_end=20, end=10),
])
def test_marks_out_of_order_are_refused(marks):
    with pytest.raises(ValueError):
        Marks(**marks)
