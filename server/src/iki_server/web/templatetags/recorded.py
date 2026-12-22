"""``{% load recorded %}``: who did something and where, as an audit row recorded them when
it happened (ADR 0025). Today's names are told apart, marked current."""

from django import template

from iki_server.audit.models import AuditEvent

register = template.Library()


@register.simple_tag
def recorded(then: str, now: str) -> str:
    """The name recorded then. With none recorded, today's, saying so: "Kinase Atlas
    (current name)". Empty when neither is known."""
    return then or (f"{now} (current name)" if now else "")


@register.simple_tag
def renamed(then: str, now: str) -> str:
    """:func:`recorded`, with today's name beside it where it has changed, on a page with
    no details to give it in: "ABL1 Atlas (current name: Kinase Atlas)"."""
    if then and now and now != then:
        return f"{then} (current name: {now})"
    return recorded(then, now)


@register.simple_tag
def actor(event: AuditEvent) -> str:
    """Who did it, by the name and email address recorded then: "Ana Ruiz (ana@lab.org)".
    System for Iki's own work."""
    then = (
        f"{event.actor_name} ({event.actor_label})"
        if event.actor_name and event.actor_label
        else event.actor_name or event.actor_label
    )
    person = event.actor
    return recorded(then, (person.name or person.email) if person is not None else "") or "System"
