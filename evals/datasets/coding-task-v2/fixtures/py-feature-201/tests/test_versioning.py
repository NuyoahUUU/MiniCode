import pytest

from src.versioning import bump_patch


def test_bump_patch_increments_patch_component():
    assert bump_patch("1.2.3") == "1.2.4"


def test_bump_patch_initializes_missing_patch_component():
    assert bump_patch("2.0") == "2.0.1"


def test_bump_patch_handles_zero_patch():
    assert bump_patch("0.9.0") == "0.9.1"


def test_bump_patch_rejects_unparsable_version():
    with pytest.raises(ValueError):
        bump_patch("release-candidate")
