from testsupport.factory import make_user


def test_factory_defaults_to_member_role():
    assert make_user("u-1")["role"] == "member"


def test_factory_keeps_explicit_role():
    assert make_user("u-2", role="admin")["role"] == "admin"


def test_factory_marks_record_active():
    assert make_user("u-3")["active"] is True
