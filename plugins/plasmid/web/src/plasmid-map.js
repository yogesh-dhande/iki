import { PlasmidMap } from "@ikisci/science/plasmid-map";
import * as iki from "@ikisci/component";

const ANNOTATE = "iki/plasmid.annotate_plasmid";
const NOT_YET =
  "Its map isn't drawn yet: it's drawn once the plasmid is annotated from the library";
const GOING = new Set(["queued", "running", "parked", "awaiting_approval"]);

/**
 * Why the map isn't drawn yet, from the plasmid's own record of its annotation (ADR 0310):
 * a run annotating it now, the calculation turned off in its project, or neither. It never
 * promises a run the project won't start.
 */
function emptyMessage(entity, offered) {
  const flag = entity?.needs_recalculation?.find((f) => f.calculation === ANNOTATE);
  const project = entity?.owner_project?.name ?? "its project";
  if (flag?.run && GOING.has(flag.run.status)) {
    return `${NOT_YET}, which ${flag.run.hrid} is doing now.`;
  }
  if (flag?.turned_off != null) {
    const why = flag.turned_off.trim().replace(/\.$/, "");
    const turnedOff = `${flag.label || "Annotating"} is turned off in ${project}${why ? `: ${why}` : ""}.`;
    return `${NOT_YET}. ${turnedOff} ${
      offered
        ? "Run annotation annotates this one."
        : `Someone who can run Annotate a plasmid from the library in ${project} can annotate this one.`
    } A project Admin can turn it back on in Automation → Triggers.`;
  }
  return `${NOT_YET}, by Annotate a plasmid from the library.`;
}

function recorded(items, source) {
  const found = Array.isArray(items) ? items : [];
  return found.length || source ? { items: found, source } : undefined;
}

class PlasmidMapAdapter extends PlasmidMap {
  #entity;
  #place;
  #primers = [];

  constructor() {
    super();
    this.addEventListener("primer-open", ({ detail }) => {
      iki.open(this, detail.id);
    });
    this.addEventListener("empty-action", () => {
      if (this.#place?.runs?.includes(ANNOTATE)) {
        iki.run(this, ANNOTATE);
      }
    });
  }
  set entity(entity) {
    this.#entity = entity;
    this.update();
  }
  set place(place) {
    this.#place = place;
    this.update();
  }
  set entities(entities) {
    this.#primers = entities?.items?.map((p) => p.hrid) ?? [];
    this.update();
  }
  update() {
    const values = this.#entity?.values ?? {};
    const offered = Boolean(this.#place?.runs?.includes(ANNOTATE));
    this.data = {
      name: values.name ?? this.#entity?.hrid ?? "",
      length: Number(values.length),
      topology: values.topology === "linear" ? "linear" : "circular",
      parts: recorded(values.annotated_features, values.annotated_with),
      orfs: recorded(values.orfs, values.orfs_found_with),
      sites: recorded(values.primer_binding_sites, values.primer_binding_sites_found_with),
      linkedPrimerIds: this.#primers,
      emptyMessage: emptyMessage(this.#entity, offered),
      emptyAction: offered ? "Run annotation" : undefined,
    };
  }
}

customElements.define("plasmid-map", PlasmidMapAdapter);
