"""Signal receivers for accounts."""

from typing import Any

from allauth.account.signals import user_signed_up
from allauth.socialaccount.models import SocialAccount
from django.contrib.auth.signals import user_logged_in, user_logged_out
from django.db.models.signals import post_save
from django.http import HttpRequest

from iki_server.accounts import session_policy
from iki_server.accounts.models import User, UserSession
from iki_server.audit import log as audit
from iki_server.web import timezones


def end_sessions_of_inactive_users(instance: User, **_: Any) -> None:  # noqa: ANN401
    """Deactivating a user (or service account) ends every session and OAuth token
    they have, at once, however they were deactivated."""
    if not instance.is_active:
        from iki_server.oauth.services import revoke_user_tokens

        ended, _ = UserSession.objects.filter(user=instance).delete()
        tokens = revoke_user_tokens(instance)
        if ended or tokens:
            audit.record(
                "user.sessions_revoked",
                target=instance,
                data={"sessions": ended, "tokens_revoked": tokens, "reason": "deactivated"},
            )


def record_sign_in(user: User, **_: Any) -> None:  # noqa: ANN401
    audit.record("user.signed_in", actor=user, target=user)


def remember_time_zone(request: HttpRequest | None, user: User, **_: Any) -> None:  # noqa: ANN401
    """Keeps the time zone of the browser someone signs in with, as the web app and the
    sign-in page tell it (``iki_time_zone``), so what Iki tells them while they're away,
    such as when a review is due, gives times as their clock shows them."""
    if request is None:
        return
    zone = timezones.zone_named(request.COOKIES.get(timezones.COOKIE))
    if zone is None:
        return
    name = timezones.zone_name(zone)
    if user.time_zone != name:
        User.objects.filter(pk=user.pk).update(time_zone=name)
        user.time_zone = name


def record_sign_out(user: User | None, **_: Any) -> None:  # noqa: ANN401
    if user is not None:
        audit.record("user.signed_out", actor=user, target=user)


def record_first_sign_in(user: User, **_: Any) -> None:  # noqa: ANN401
    audit.record("user.created", actor=user, target=user, data={"name": user.name})


def record_identity(instance: SocialAccount, created: bool, **_: Any) -> None:  # noqa: ANN401
    """An identity added to an account other than by signing in through Iki's checks
    (:meth:`~iki_server.accounts.adapters.SocialAccountAdapter.pre_social_login`), such as
    from a shell or the admin, is recorded: who it signs in as is the audit trail's subject."""
    if not created or getattr(instance, "_iki_signed_in", False):
        return
    audit.record(
        "user.identity_added",
        target=instance.user,
        data={"provider_id": instance.provider, "uid": instance.uid},
    )


def connect() -> None:
    post_save.connect(end_sessions_of_inactive_users, sender=User, dispatch_uid="iki-end-sessions")
    post_save.connect(record_identity, sender=SocialAccount, dispatch_uid="iki-record-identity")
    user_logged_in.connect(session_policy.start, dispatch_uid="iki-session-start")
    user_logged_in.connect(record_sign_in, dispatch_uid="iki-audit-sign-in")
    user_logged_in.connect(remember_time_zone, dispatch_uid="iki-remember-time-zone")
    user_logged_out.connect(record_sign_out, dispatch_uid="iki-audit-sign-out")
    user_signed_up.connect(record_first_sign_in, dispatch_uid="iki-audit-first-sign-in")
