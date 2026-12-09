from dbadmin.audit import mask_params


def test_mask_params_hides_secrets():
    result = mask_params({"user": "ivanov", "password": "qwerty", "api_token": "abc"})
    assert result == {"user": "ivanov", "password": "***", "api_token": "***"}
