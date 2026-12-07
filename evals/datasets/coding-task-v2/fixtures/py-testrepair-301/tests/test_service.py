from src.service import display_label
from testsupport.factory import make_user


def test_display_label_uses_role():
    assert display_label(make_user("u-9")) == "u-9 (member)"
