"""The dev users' authenticator codes: Keycloak takes each code only once."""

import base64
import time

import pytest
from deploy.dev import sso


def test_a_second_sign_in_within_the_same_window_waits_for_the_next_code(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = [1_000_000 * 30 + 29.5]  # half a second before the window ends
    monkeypatch.setattr(time, "time", lambda: clock[0])
    monkeypatch.setattr(time, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds))
    seed = base64.b64encode(base64.b32encode(b"12345678901234567890")).decode()
    monkeypatch.setattr(sso, "kubectl", lambda *_: seed)
    monkeypatch.setattr(sso, "_OTP_WINDOWS", {})

    first = sso.totp("carol")
    second = sso.totp("carol")

    assert second != first
    assert clock[0] >= 1_000_001 * 30  # it waited into the next window
    now = clock[0]
    sso.totp("alice")
    assert clock[0] == now  # someone else's code isn't held back
