/** A new run's address: `?action=…&entities=PRT-000001,PRT-000002`. */

export interface NewRunSearch extends StepSearch {
  action?: string | undefined;
  /** HRIDs, comma-separated. */
  entities?: string | undefined;
  file?: string | undefined;
  fileParam?: string | undefined;
}

const UUID = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;

const HRIDS = /^[A-Za-z0-9-]+(,[A-Za-z0-9-]+)*$/;

export function validateNewRunSearch(search: Record<string, unknown>): NewRunSearch {
  const out: NewRunSearch = {};
  if (typeof search["action"] === "string" && search["action"]) out.action = search["action"];
  const entities = search["entities"];
  if (typeof entities === "string" && HRIDS.test(entities)) out.entities = entities.toUpperCase();
  const file = search["file"];
  const param = search["fileParam"];
  if (
    typeof file === "string" &&
    UUID.test(file) &&
    typeof param === "string" &&
    /^[a-z][a-z0-9_]{0,62}$/.test(param)
  ) {
    out.file = file;
    out.fileParam = param;
  }
  return { ...out, ...stepSearch(search) };
}

/** A notebook entry's step some work is done from (ADR 0335), from a form's address: all
 * three, or none. */
export interface StepSearch {
  /** The notebook entry, by HRID. */
  entry?: string | undefined;
  /** That step's block ID. */
  step?: string | undefined;
  /** The key that makes the work once for the step, however often it's sent. */
  stepKey?: string | undefined;
}

export function stepSearch(search: Record<string, unknown>): StepSearch {
  const { entry, step, stepKey } = search;
  if (
    typeof entry === "string" &&
    /^[A-Za-z0-9-]{1,64}$/.test(entry) &&
    typeof step === "string" &&
    UUID.test(step) &&
    typeof stepKey === "string" &&
    UUID.test(stepKey)
  ) {
    return { entry: entry.toUpperCase(), step, stepKey };
  }
  return {};
}
