import pytest

from dbadmin.db import DbAdminError
from dbadmin.users import generate_password, validate_name


def test_generated_password_is_strong():
    for _ in range(50):
        password = generate_password()
        assert len(password) >= 12
        assert any(c.islower() for c in password)
        assert any(c.isupper() for c in password)
        assert any(c.isdigit() for c in password)


def test_validate_name_accepts_normal_name():
    validate_name("ivanov")


@pytest.mark.parametrize("bad", ["Ivanov", "ab", "1user", "user;drop", "a b", "tpl_app"])
def test_validate_name_rejects_bad_names(bad):
    with pytest.raises(DbAdminError):
        validate_name(bad)
