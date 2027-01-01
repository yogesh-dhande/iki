# 0447. The structure viewer turns and finds residues without a pointer

- Status: Accepted
- Date: 2027-01-01
- Refines: [0085](0085-types-configure-ikis-own-viewers.md)

## Context

The structure viewer is Mol\* in a sandboxed frame (ADR 0085). Mol\* turns
and zooms the camera by dragging and scrolling, pans by dragging with the
secondary button, and finds a residue by clicking it in the model or the
sequence. Its camera keys (I, O, T, G; W, A, S, D, R, F, Q, E) act only
while the pointer rests over the model, and then whatever has focus, so a
letter typed or dictated elsewhere can spin or reset the model. Mol\*'s
theme draws no focus ring on its controls, and its menus draw themselves
anew when they open, taking the focused control with them.

A scientist who uses a keyboard, a switch or speech, or who can't hold a
drag steady, still needs to frame a view, find a residue by its number and
know what is near it.

## Decision

**The viewer adds controls of its own above Mol\*'s.** The
`<iki-structure-viewer>` element draws them, so every page that uses it
has them, and in Iki's frame they come first in the tab order. Rotate
left, right, up and down turn the structure 15°, so 24 steps turn it all
the way round. Pan moves it a tenth of the view's height. Zoom in brings
the camera a fifth closer, and Zoom out undoes that. Each button is named
for what the structure does on screen, and a step and its opposite undo
each other. Reset view puts the camera back where the scene opened: a
saved view's camera, or else Mol\*'s opening view, looking down z with y
up. Mol\*'s own Reset Zoom keeps the way the camera faces. Each button
works by click, tap, Enter or Space.

**Go to residue takes a chain and a residue number** in the authors'
numbering, with an insertion code where the residue has one (52A). It
selects the residue as Mol\*'s residue list does. It focuses on it as a
click does: the camera centres on it and Mol\* shows its surroundings. It
writes the residue and every residue with an atom within 5 Å of its atoms
to one polite status line ("CYS 3, chain A; within 5 Å: THR 1, THR 2, …").
Neighbours in another chain carry their chain's name. The neighbours come
from the same Mol\* query its focus draws, so the text and the picture
agree. The selection is reported and saved like any other, so a saved view
keeps it.

**The 3D view takes focus.** It is a named application with a visible
ring. There, the arrow keys rotate, Shift with an arrow key pans, and plus
and minus zoom, taking the same steps as the buttons.

**Mol\*'s character-key bindings are off.** The viewer removes every key
binding of a letter, digit or the space bar, alone or with Shift, from
Mol\*'s trackball and camera controls, through Mol\*'s own binding settings. Bindings with Ctrl, Alt
or Meta stay, as do those with arrow keys. Mol\* reads a key only when
the document's body is its target and the pointer is over the canvas. Keys
pressed in the focused view never reach it, because the view is inside the
element's shadow root. So a key filter would only leave Mol\*'s Controls
Info listing keys that do nothing. Without the bindings the help stays
true, and the page's own keys reach the page.

**Every control in the viewer shows its focus.** One outline rule in the
viewer's stylesheet covers its own controls and Mol\*'s, in both themes.
It sits in a cascade layer, whose `!important` comes before the
`!important` in Mol\*'s theme. A side panel that Mol\* has collapsed to
nothing is hidden, so it isn't a tab stop. Mol\*'s secondary labels use
`#735f44` on its light panels, which gives at least 4.5:1. When a control
opened from the keyboard loses focus as Mol\* redraws it, focus moves to
the first item that opened. If nothing opened, it returns to the
redrawn control.

Iki's frame is 4rem taller, so Mol\*'s layout keeps the room it had.

## Consequences

- The camera and a residue's surroundings can be reached by keyboard, tap
  or speech, as well as by drag.
- The viewer module is about 5 KB larger gzipped. Its size budget is
  1,210,000 bytes.
- The viewer relies on Mol\*'s class names for its viewport
  (`.msp-viewport`), panels (`.msp-scrollable-container`) and secondary
  labels. It also relies on the names of Mol\*'s key bindings. A Mol\*
  upgrade rechecks them with the browser tests.
- Ranges and lists of residues still go through Mol\*'s sequence panel and
  its Atom/Residue Identifier List. The viewer has no residue list of its
  own.

## Alternatives considered

- **Controls on Iki's page, outside the frame.** They would use the app's
  styles, but each step would be a message through the frame's port. Only
  Iki's page would have them, not every page that uses the element.
- **A capture-phase filter that drops letter keys.** See above: Mol\*
  never sees keys from the focused view, so the filter would change nothing
  there and would leave Mol\*'s help listing keys that don't work.
