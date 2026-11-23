"""The package imports and reports a version."""

import scopecraft


def test_version_is_set() -> None:
    assert scopecraft.__version__
    assert scopecraft.__version__ != "0.0.0"
