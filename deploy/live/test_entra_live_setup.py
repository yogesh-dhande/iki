"""Pure checks for the Microsoft Entra fixture setup."""

import base64

import pytest
from idp.config import LiveIdpError
from idp.entra import DEFAULT_APP_ROLE, code_for_seed, fixture_user_role


def test_entra_fixture_uses_the_default_role_only_for_apps_without_roles() -> None:
    assert fixture_user_role([]) == DEFAULT_APP_ROLE


def test_entra_fixture_uses_the_non_gallery_user_role() -> None:
    roles = [
        {
            "id": "access-role",
            "displayName": "msiam_access",
            "allowedMemberTypes": ["User"],
            "isEnabled": True,
        },
        {
            "id": "user-role",
            "displayName": "User",
            "allowedMemberTypes": ["User"],
            "isEnabled": True,
        },
    ]
    assert fixture_user_role(roles) == "user-role"

    roles[1]["isEnabled"] = False
    assert fixture_user_role(roles) == "access-role"


def test_entra_fixture_never_assigns_an_unrelated_role() -> None:
    roles = [
        {
            "id": "admin-role",
            "displayName": "Admin",
            "allowedMemberTypes": ["User"],
            "isEnabled": True,
        },
    ]
    with pytest.raises(LiveIdpError, match="no enabled fixture user role"):
        fixture_user_role(roles)


def test_entra_fixture_generates_a_six_digit_oath_code() -> None:
    # RFC 6238 Appendix B uses the same SHA-1 counter and an eight-digit code.
    seed = base64.b32encode(b"12345678901234567890").decode()
    assert code_for_seed(seed, at=59) == "287082"
