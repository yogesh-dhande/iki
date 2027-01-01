# 0448. Dialogs point at what needs attention, and keys act where focus is

- Status: Accepted
- Date: 2027-01-01
- Builds on [0029](0029-react-web-app.md) and
  [0176](0176-the-app-is-laid-out-around-a-sidebar-and-what-you-can-read.md)

## Context

Most of what a person confirms in the web app is asked in one dialog
component: signing, holds, states, requests to services, addenda, the
notebook's dialogs and about a hundred others. Many of them are short
forms, and the page checks their fields when the person confirms. A form
page (`useForm`) already says "Check the highlighted fields." at its top
and moves focus to the first field that needs attention. A dialog needs
the same, or a person who can't see the page hears nothing when a confirm
is refused.

Every dialog was announced as an alert dialog, which is meant for an
interruption that needs an answer, such as a question before deleting
something. A short form is a dialog.

Some things the person watches end on their own, such as a run. The page
shows its new status, but a screen reader hears nothing unless focus is
on it.

A list's search took a bare "/" from anywhere on the page. A single key
that acts from anywhere fires by accident for people who dictate, or who
press keys while moving through the page, and it can't be turned off.

## Decision

**A confirm is checked as a form is.** After each confirm, and again once
the answer to what it sent arrives, the dialog looks for a field that needs
attention (`aria-invalid="true"`). This covers fields that the page's own
checks flagged and fields that Iki's refusal flagged. If one does, the
dialog says "Check the highlighted fields." in an alert at its top, and
focus moves to the first such field. A radio group marks its first choice,
as a checkbox group does, so focus has somewhere to go. This check is part
of the dialog component, so every dialog does it with no code of its own. A confirm is never sent by Enter in a field, so a
signature is always a deliberate press.

**Only what's hard to undo interrupts.** A dialog whose confirm is a
danger action, such as deleting, archiving, removing, declining or
putting on hold, is an alert dialog. Every other dialog is a dialog. The
role follows the confirm's variant, so a dialog's role and the weight of
its button can't disagree.

**An end the page watches is said once, as it happens.** When a run that
the page watches ends, the page says how it ended, such as "RUN-000230
succeeded.", through its confirmations. These are a polite status at the
foot of the page, so a screen reader announces the message wherever focus
is. Nothing is said when the page opens on a run that has already ended,
nor for each line of the run's log, nor for a decision on the run's
approval, which the person who decides says. The same hook that reads
again what an end changed (`useRefreshWhenDone`) finds the end, so what
is said and what is read again can't disagree.

**Keys act where focus is.** The app's shortcut that acts from anywhere
uses a modifier: ⌘K or Ctrl+K opens the palette. A single character key
acts only inside the focused component, such as a viewer's own keys. What
shows on hover or focus, such as a mention's card, closes on Escape
wherever focus is, and shows again on the next hover or focus.

## Consequences

- Positive: every dialog, including those added later, says what needs
  attention and moves focus there, with no code in its page.
- Positive: screen readers announce alert dialogs only for what's hard to
  undo, so an alert dialog keeps its weight.
- Positive: a run's end is announced once, in the same words as its
  status.
- Negative: a person who used "/" to reach a list's search now uses Tab
  or the palette.
- Negative: a field in a dialog that is marked invalid for another reason
  also takes focus after a confirm.

## Alternatives considered

- **A keyboard shortcuts setting to turn "/" off.** Iki had only this one
  single-key shortcut, so a setting would be extra machinery for one key.
- **Each page focusing its own fields.** About a dozen pages would each
  need the same code, and a new dialog would start without it.
- **A separate prop for the dialog's role.** It would duplicate what the
  confirm's variant already says, and the two could disagree.
