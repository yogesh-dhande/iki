"""Monthly run budgets on the server-rendered pages (ADR 0050): a person's authorized apps
and their grants, and an Org Admin's service accounts. They call the same services as the
API, in the person's own web session."""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from django import forms
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect
from django.utils import timezone

from iki_server.accounts.models import User
from iki_server.org.services import Refused
from iki_server.runs import approvals, budgets, preauthorisations
from iki_server.runs.models import RunPreauthorisation
from iki_server.runs.preauthorisations import Balance, Credential

#: What a budget can cover, as the form offers it.
KINDS = [
    ("container", "Container runs"),
    ("vm", "VM runs"),
    ("outside_api", "Priced outside APIs"),
]
_WORDS = {"container": "container runs", "vm": "VM runs", "outside_api": "priced outside APIs"}

KINDS_HELP = (
    "A run that needs a kind you leave out waits for approval. Choosing priced outside APIs "
    "agrees, for you, to send data to the outside APIs approved for each project, as each "
    "API’s statement says."
)


def covers(kinds: Sequence[str]) -> str:
    """ "Container runs, VM runs and priced outside APIs"."""
    words = [_WORDS[k] for k, _ in KINDS if k in kinds]
    text = words[0] if len(words) < 2 else f"{', '.join(words[:-1])} and {words[-1]}"
    return text[:1].upper() + text[1:]


class RunBudgetForm(forms.Form):
    amount = forms.DecimalField(
        label="Each month",
        min_value=Decimal("0.01"),
        max_digits=14,
        decimal_places=2,
        error_messages={
            "required": "Enter what it may spend in a month, such as 50.",
            "invalid": "Enter an amount, such as 50 or 49.99.",
            "min_value": "Enter an amount more than zero.",
            "max_decimal_places": "Give it to the cent at most, such as 49.99.",
            "max_digits": "Enter a smaller amount.",
            "max_whole_digits": "Enter a smaller amount.",
        },
    )
    kinds = forms.MultipleChoiceField(
        label="Covers",
        choices=KINDS,
        widget=forms.CheckboxSelectMultiple,
        help_text=KINDS_HELP,
        error_messages={"required": "Choose at least one kind of run."},
    )

    def __init__(self, *args: Any, currency: str, **kwargs: Any) -> None:  # noqa: ANN401
        super().__init__(*args, **kwargs)
        self.fields[
            "amount"
        ].help_text = (
            f"In {currency}, for every project together. Months are calendar months in UTC."
        )


@dataclass(frozen=True)
class Budget:
    """One credential's run budget, as a page shows it."""

    credential: Credential
    anchor: str
    #: Its budget, in force or ended, not revoked.
    row: RunPreauthorisation | None
    balance: Balance | None
    ended: bool
    #: For a token: its own budget was revoked, so it never falls back to its grant's.
    revoked: bool
    #: Someone else set it, so only they may change or revoke it.
    other: User | None
    form: RunBudgetForm
    open: bool

    @property
    def kind(self) -> str:
        """token, grant or trigger."""
        return self.credential.key.partition("-")[0]

    @property
    def covers(self) -> str:
        return covers(self.row.kinds) if self.row else ""

    def money(self, amount: Decimal) -> str:
        assert self.row is not None  # noqa: S101 - only called with a budget
        return budgets.money(amount, self.row.currency)

    @property
    def amount(self) -> str:
        return self.money(self.row.amount) if self.row else ""

    @property
    def spent(self) -> str:
        return self.money(self.balance.spent) if self.balance else ""

    @property
    def reserved(self) -> str:
        return self.money(self.balance.reserved) if self.balance else ""

    @property
    def remaining(self) -> str:
        return self.money(self.balance.remaining) if self.balance else ""

    @property
    def month(self) -> str:
        return f"{self.balance.month:%B %Y}" if self.balance else ""


def _anchor(key: str) -> str:
    return "budget-" + re.sub(r"[^A-Za-z0-9-]", "-", key)


def _name(item: Credential) -> str:
    return f"this token of {item.label}" if item.key.startswith("token-") else item.label


class RunBudgets:
    """The run budgets of `items`, the credentials a page manages, and its forms' posts."""

    def __init__(self, request: HttpRequest, me: User, items: Sequence[Credential]) -> None:
        self.request = request
        self.me = me
        self.items = list(items)
        self.currency = budgets.currency()
        self._bound: tuple[str, RunBudgetForm] | None = None

    @property
    def refused(self) -> bool:
        """Whether a posted budget was refused, so the page shows its form with why."""
        return self._bound is not None

    @staticmethod
    def of(me: User) -> list[Credential]:
        """What `me` may give budgets to; nothing outside a person's own web session."""
        if not approvals.in_person(me):
            return []
        return preauthorisations.credentials(me)

    def post(self) -> HttpResponse | None:
        """Sets, changes or revokes a budget, if that's what was posted."""
        action = self.request.POST.get("action")
        if action not in ("set_budget", "revoke_budget"):
            return None
        if not approvals.in_person(self.me):
            raise PermissionDenied
        key = self.request.POST.get("credential", "")
        item = next((c for c in self.items if c.key == key), None)
        if item is None:
            messages.error(self.request, "That access has ended, so it has no run budget now.")
            return redirect(self.request.path)
        done = redirect(f"{self.request.path}#{_anchor(key)}")
        if action == "revoke_budget":
            try:
                preauthorisations.revoke(self.me, key)
            except preauthorisations.BudgetOwnerRequired as refusal:
                messages.error(self.request, refusal.detail)
            else:
                messages.success(
                    self.request,
                    f"Revoked the run budget for {_name(item)}. Its costly runs wait for "
                    "approval again.",
                )
            return done
        form = RunBudgetForm(self.request.POST, prefix=_anchor(key), currency=self.currency or "")
        if form.is_valid():
            changed = RunPreauthorisation.objects.filter(credential=key, revoked_at=None).exists()
            try:
                row = preauthorisations.set_budget(
                    self.me, key, form.cleaned_data["amount"], form.cleaned_data["kinds"], None
                )
            except Refused as refusal:
                if not self.currency:
                    # Without prices, the page offers no form to say it beside.
                    messages.error(self.request, str(refusal))
                    return done
                form.add_error(None, str(refusal))
            except preauthorisations.RunKindDenied as denial:
                form.add_error(None, denial.detail)
            except preauthorisations.BudgetOwnerRequired as denial:
                # The page shows the owner instead of an editable form.
                messages.error(self.request, denial.detail)
                return done
            else:
                amount = budgets.money(row.amount, row.currency)
                messages.success(
                    self.request,
                    f"Changed the run budget for {_name(item)} to {amount} a month."
                    if changed
                    else f"Set a run budget of {amount} a month for {_name(item)}.",
                )
                return done
        self._bound = (key, form)
        return None

    def shown(self) -> list[Budget]:
        """Each of the page's credentials with its budget, oldest first."""
        chosen = sorted(self.items, key=lambda c: c.issued_at)
        rows = {
            r.credential: r
            for r in RunPreauthorisation.objects.filter(
                credential__in=[c.key for c in chosen]
            ).select_related("authorised_by")
        }
        now = timezone.now()
        found = []
        for item in chosen:
            row = rows.get(item.key)
            current = row if row and row.revoked_at is None else None
            mine = row is None or row.authorised_by_id == self.me.pk
            bound = self._bound and self._bound[0] == item.key
            form = (
                self._bound[1]
                if self._bound and bound
                else RunBudgetForm(
                    prefix=_anchor(item.key),
                    currency=self.currency or "",
                    initial={
                        "amount": current.amount if current else None,
                        "kinds": current.kinds if current else ["container", "vm"],
                    },
                )
            )
            found.append(
                Budget(
                    credential=item,
                    anchor=_anchor(item.key),
                    row=current,
                    balance=preauthorisations.balance(current, now) if current else None,
                    ended=bool(current and current.expires_at and current.expires_at <= now),
                    revoked=bool(row and row.revoked_at and item.key.startswith("token-")),
                    other=None if mine or row is None else row.authorised_by,
                    form=form,
                    open=bool(bound),
                )
            )
        return found
