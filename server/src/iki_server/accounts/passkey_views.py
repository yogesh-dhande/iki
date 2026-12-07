"""Same-origin browser endpoints for personal setup and passkey sign-in."""

import json
from typing import Any, Literal

from django.core.exceptions import RequestDataTooBig
from django.db import transaction
from django.http import Http404, HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from iki_server.accounts import passkeys
from iki_server.setup.models import Installation
from iki_server.web.middleware import PERMISSIONS_POLICY
from iki_server.web.ratelimit import RateLimiter, client_key

MAX_RESPONSE_BYTES = 64 * 1024
INVALID_PROOF = (
    "Iki couldn’t verify this request. Try again with your passkey or ask for a new invitation."
)
limiter = RateLimiter("passkeys", limit_per_minute=20)
Step = Literal["register", "confirm", "enroll", "login", "authenticate"]


def page(
    request: HttpRequest,
    installation: Installation,
    *,
    next_url: str = "/",
    signing_id: str = "",
    replacing: bool = False,
) -> HttpResponse:
    from iki_server.setup import bootstrap

    if not installation.is_personal or not passkeys.at_origin(request, installation):
        raise Http404
    enrolling = replacing or not installation.is_set_up
    invitation = bootstrap.pending(request) if not enrolling and not signing_id else None
    if invitation:
        request.iki_form_action_extra = [invitation.provider.authorization_origin]  # type: ignore[attr-defined]
    response = render(
        request,
        "accounts/passkey.html",
        {
            "enrolling": enrolling,
            "replacing": replacing,
            "signing_id": signing_id,
            "next": next_url,
            "conversion_provider": invitation.provider if invitation else None,
        },
    )
    response["Permissions-Policy"] = PERMISSIONS_POLICY.replace(
        "publickey-credentials-get=()", "publickey-credentials-get=(self)"
    ).replace("publickey-credentials-create=()", "publickey-credentials-create=(self)")
    return response


@never_cache
@require_GET
def setup(request: HttpRequest) -> HttpResponse:
    """Where the owner's invitation link leads (``iki-server owner_link``): its code is in
    the link's fragment, which browsers never send, so it reaches no server or log. Before
    setup, the first owner creates their passkey here; after, the owner replaces theirs."""
    installation = Installation.get()
    return page(request, installation, replacing=installation.is_set_up)


def data(request: HttpRequest) -> dict[str, Any]:
    if request.content_type != "application/json":
        raise passkeys.PasskeyError
    try:
        body = request.body
    except RequestDataTooBig:
        raise passkeys.PasskeyError from None
    found = json.loads(body) if len(body) <= MAX_RESPONSE_BYTES else None
    if not isinstance(found, dict):
        raise passkeys.PasskeyError
    return found


def verify_origin(request: HttpRequest, installation: Installation) -> None:
    if (
        not installation.is_personal
        or not passkeys.at_origin(request, installation)
        or request.headers.get("Origin") != installation.passkey_origin
    ):
        raise passkeys.PasskeyError


def proof(body: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    key = body.get("ceremony")
    credential = body.get("credential")
    if not isinstance(key, str) or len(key) != 36 or not isinstance(credential, dict):
        raise passkeys.PasskeyError
    return key, credential


@never_cache
@require_POST
def ceremony(request: HttpRequest, step: Step) -> JsonResponse:
    from iki_server.accounts.views import safe_next

    if not limiter.allow(client_key(request)):
        return JsonResponse({"error": "Too many attempts. Try again in a minute."}, status=429)
    # Replacing a passkey needs only the invitation, whoever is signed in this browser.
    if request.user.is_authenticated and step in ("login", "authenticate"):
        return JsonResponse({"error": "You’re already signed in."}, status=403)
    with transaction.atomic():
        installation = Installation.locked()
        try:
            verify_origin(request, installation)
            body = data(request)
            if step == "register":
                token = body.get("code")
                if not isinstance(token, str) or len(token.strip()) != 43:
                    raise passkeys.PasskeyError
                return JsonResponse(
                    passkeys.registration_options(request, installation, token.strip())
                )
            if step == "login":
                return JsonResponse(passkeys.assertion_options(request, installation))
            key, credential = proof(body)
            if step == "confirm":
                return JsonResponse(passkeys.register(request, installation, key, credential))
            if step == "enroll":
                user = passkeys.enroll(request, installation, key, credential)
            else:
                user = passkeys.authenticate(request, installation, key, credential)
        except passkeys.INVALID_RESPONSE:
            return JsonResponse({"error": INVALID_PROOF}, status=403)
        passkeys.sign_in(request, user)
    next_url = body.get("next")
    return JsonResponse(
        {"redirect": safe_next(request, candidate=next_url if isinstance(next_url, str) else "")}
    )
