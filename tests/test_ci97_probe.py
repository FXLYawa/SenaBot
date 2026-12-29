"""Temporary check of failure reporting on the CI draft PR only."""

import pytest


@pytest.mark.parametrize("value", [pytest.param(0, id="ci97-intentional-failure")])
def test_ci_failure_signal(value):
    assert value == 1
