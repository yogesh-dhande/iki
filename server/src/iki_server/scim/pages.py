"""The Org Admin's sign-in and provisioning page: identity provider, SCIM token, group links."""

from datetime import timedelta
from uuid import UUID

from django.contrib import messages
from django.db import transaction
from django.db.models import Count
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

from iki_server.accounts.models import Kind, User
from iki_server.accounts.signing import SigningPolicy, active_provider
from iki_server.accounts.signing_forms import SigningAssuranceForm
from iki_server.audit import log as audit
from iki_server.org import permissions
from iki_server.org import services as org_services
from iki_server.org.models import Team, TeamMembership, TeamRole
from iki_server.org.permissions import Action
from iki_server.org.views import _user, page, refusals
from iki_server.scim import services, tokens
from iki_server.scim.models import ScimGroup
from iki_server.setup import personal
from iki_server.setup.models import BootstrapInvitation, Installation, PersonalPasskey

#: Warn this long before the SAML signing certificate expires.
CERTIFICATE_WARNING = timedelta(days=30)
NEW_TEAM = "new"


def _scim_base_url(request: HttpRequest) -> str:
    return request.build_absolute_uri(reverse("scim:users")).removesuffix("Users")


@page("GET", "POST")
@refusals
def sign_in_settings(request: HttpRequest) -> HttpResponse:
    permissions.require(request.user, Action.ORG_MANAGE)
    me = _user(request)
    new_token = None
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "create_token":
            if Installation.get().is_personal:
                raise org_services.Refused(
                    "Provisioning comes with sign-in through your organization’s identity "
                    "provider. Switch to SSO first."
                )
            # Shown on this response only; never stored or redirected with.
            try:
                hours = int(request.POST.get("overlap_hours", tokens.DEFAULT_OVERLAP_HOURS))
            except ValueError as error:
                raise org_services.Refused("Choose the overlap in whole hours.") from error
            new_token = tokens.create(by=me, overlap_hours=hours)
        elif action == "approve_token":
            try:
                token_id = UUID(request.POST.get("token", ""))
            except ValueError as error:
                raise org_services.Refused("Choose a SCIM token to approve.") from error
            tokens.approve(token_id, by=me)
            messages.success(request, "Approved the SCIM token. Provisioning can use it now.")
            return redirect(request.path)
        elif action == "revoke_token":
            try:
                token_id = UUID(request.POST.get("token", ""))
            except ValueError as error:
                raise org_services.Refused("Choose a SCIM token to revoke.") from error
            if tokens.revoke(token_id, by=me):
                messages.success(request, "Revoked the SCIM token.")
            return redirect(request.path)
        elif action == "disable":
            tokens.disable(by=me)
            messages.success(request, "Provisioning is off.")
            return redirect(request.path)
    provider = active_provider()
    signing_form = None
    if provider is not None:
        change = request.method == "POST" and request.POST.get("action") == "save_signing_assurance"
        signing_form = SigningAssuranceForm(
            request.POST if change else None,
            protocol=provider.protocol,
            provider=provider,
            require_reason=True,
        )
        if change and signing_form.is_valid():
            with transaction.atomic():
                active = active_provider(lock=True)
                if active is not None and str(active.pk) == request.POST.get("provider"):
                    policy: SigningPolicy = signing_form.cleaned_data["policy"]
                    before = {"mode": active.signing_assurance, "contexts": active.signing_contexts}
                    after = {"mode": policy.mode, "contexts": list(policy.contexts)}
                    if before != after:
                        active.signing_assurance = policy.mode
                        active.signing_contexts = list(policy.contexts)
                        active.save(
                            update_fields=["signing_assurance", "signing_contexts", "updated_at"]
                        )
                        audit.record(
                            "identity_provider.signing_assurance_changed",
                            actor=me,
                            target=active,
                            data={
                                "before": before,
                                "after": after,
                                "reason": signing_form.cleaned_data["signing_reason"],
                            },
                        )
                    messages.success(request, "Saved signing assurance.")
                    return redirect(request.path)
            messages.error(
                request, "The identity provider changed. Review its settings and try again."
            )
            return redirect(request.path)
    expires = provider.saml_certificate_expires_at if provider else None
    installation = Installation.get()
    personal_mode = None
    if installation.is_personal:
        passkey = PersonalPasskey.objects.select_related("owner").first()
        switch = (
            BootstrapInvitation.objects.select_related("provider")
            .filter(converts_personal=True, expires_at__gt=timezone.now())
            .first()
        )
        personal_mode = {
            "owner": passkey.owner if passkey else None,
            "origin": installation.passkey_origin,
            "loopback": personal.is_loopback(installation.passkey_origin),
            "set_up_at": installation.setup_completed_at,
            "switch": switch,
        }
    groups = ScimGroup.objects.select_related("team").annotate(size=Count("memberships"))
    live = list(
        tokens.live().select_related("created_by", "approved_by").order_by("-created_at", "-pk")
    )
    waiting = tokens.pending().select_related("created_by").first()
    return render(
        request,
        "scim/settings.html",
        {
            "personal_mode": personal_mode,
            "provider": provider,
            "signing_form": signing_form,
            "certificate_expiring": expires is not None
            and expires - timezone.now() < CERTIFICATE_WARNING,
            "tokens": live,
            "waiting": waiting,
            "can_approve": waiting is not None and waiting.created_by_id != me.pk,
            "can_rotate": len(live) == 1 and waiting is None,
            "overlap_hours": tokens.DEFAULT_OVERLAP_HOURS,
            "max_overlap_hours": tokens.MAX_OVERLAP_HOURS,
            "new_token": new_token,
            "scim_url": _scim_base_url(request),
            "groups": groups,
            "teams": Team.objects.filter(archived_at__isnull=True).order_by("name"),
            "provisioned": User.objects.filter(provisioned_at__isnull=False).count(),
            "not_provisioned": User.objects.filter(
                kind=Kind.PERSON, provisioned_at__isnull=True, is_active=True
            ).count(),
        },
        status=400 if signing_form is not None and signing_form.errors else 200,
    )


@page("GET", "POST")
@refusals
def group_link(request: HttpRequest, group_id: str) -> HttpResponse:
    """Review and confirm linking a group to a team, or unlink it."""
    permissions.require(request.user, Action.ORG_MANAGE)
    me = _user(request)
    group = get_object_or_404(ScimGroup.objects.select_related("team"), pk=group_id)
    choice = request.POST.get("team") or request.GET.get("team") or ""
    if request.method == "POST" and request.POST.get("action") == "unlink":
        team = group.team
        services.unlink_group(group, by=me)
        if team is not None:
            messages.success(
                request,
                f"Unlinked {group.display_name}. {team.name} keeps its current members.",
            )
        return redirect("identity:sign_in_settings")
    team = None
    if choice and choice != NEW_TEAM:
        team = get_object_or_404(Team.objects.filter(archived_at__isnull=True), pk=choice)
    elif choice != NEW_TEAM:
        return redirect("identity:sign_in_settings")
    if request.method == "POST" and request.POST.get("action") == "link":
        demoted: list[str] = []
        try:
            with transaction.atomic():
                if team is None:
                    team = org_services.create_team(group.display_name, "", by=me)
                else:
                    demoted = _demote_shown_admins(team, request.POST.getlist("demote"), by=me)
                services.link_group(group, team, by=me)
        except org_services.Refused as refusal:
            messages.error(request, str(refusal))
            return redirect(f"{request.path}?team={choice}")
        said = f"Linked {group.display_name} to {team.name}. It now decides who is on it."
        if len(demoted) == 1:
            said += f" {demoted[0]} is an ordinary member now."
        elif demoted:
            said += f" {', '.join(demoted[:-1])} and {demoted[-1]} are ordinary members now."
        messages.success(request, said)
        # Back where it started: the team's page is the web app's, which shows no messages.
        return redirect("identity:sign_in_settings")
    if team is None:
        joining, leaving, admins = list(group.members.order_by("email")), [], []
    else:
        preview = services.preview_link(group, team)
        joining, leaving = preview.joining, preview.leaving
        admins = [m.user for m in _admins(team)]
    return render(
        request,
        "scim/group_link.html",
        {
            "group": group,
            "team": team,
            "choice": choice,
            "joining": joining,
            "leaving": leaving,
            "admins": admins,
            "other_groups": list(
                ScimGroup.objects.filter(team=team).exclude(pk=group.pk) if team else []
            ),
        },
    )


def _admins(team: Team) -> list[TeamMembership]:
    return list(
        team.memberships.filter(role=TeamRole.ADMIN)
        .select_related("user")
        .order_by("user__name", "user__email")
    )


def _demote_shown_admins(team: Team, shown: list[str], *, by: User) -> list[str]:
    """Makes the Team Admins the page showed ordinary members, as linking needs (ADR 0341),
    each told and audited, and returns their names. Only those it showed: anyone appointed
    since is still a Team Admin, so linking is refused and the page shows them for review."""
    demoted = []
    for membership in _admins(team):
        if str(membership.user_id) in shown:
            org_services.set_team_role(team, membership.user, TeamRole.MEMBER, by=by)
            demoted.append(membership.user.get_full_name())
    if appointed := _admins(team):
        names = ", ".join(m.user.get_full_name() for m in appointed)
        raise org_services.Refused(
            f"{names} became a Team Admin of {team.name} after you opened this page, so "
            "nothing changed. Review the link again."
        )
    return demoted
