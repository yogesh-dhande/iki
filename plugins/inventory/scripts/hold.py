"""Extend a withdrawn container's hold to the stock made from it (ADR 0264, ADR 0321)."""

import iki_action as iki


def hold(run: iki.Run) -> iki.Output:
    source = run.input("source")
    tubes = run.inputs("tubes")
    # Iki checks at launch that each was split or transferred from the source, and says
    # so of each: a container it doesn't say so of isn't held, whatever was selected.
    stray = [tube.hrid for tube in tubes if tube.get("derived_from") != source.id]
    if stray:
        raise iki.Refused(
            f"{', '.join(stray)} {'was' if len(stray) == 1 else 'were'} not split or "
            f"transferred from {source.hrid}, so {'it is' if len(stray) == 1 else 'they are'} "
            "not held as its stock."
        )
    out = run.output()
    if not source["values"].get("on_hold"):
        return out
    # Iki writes why each is held: the source and its hold, and the launcher's reason.
    holds = [
        # Held only as the run read it, as the source's hold is checked too.
        {"entity": tube.id, "require_unchanged": True}
        for tube in tubes
        # One already on hold keeps its own hold, and its reason.
        if not tube["values"].get("on_hold")
    ]
    if holds:
        out.extra["holds"] = {"tubes": holds}
    return out


if __name__ == "__main__":
    iki.main(hold)
