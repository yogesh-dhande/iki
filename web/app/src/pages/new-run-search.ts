/** A new run's address: `?action=…&entities=PRT-000001,PRT-000002`. */

export interface NewRunSearch {
  action?: string | undefined;
  /** HRIDs, comma-separated. */
  entities?: string | undefined;
  file?: string | undefined;
  fileParam?: string | undefined;
}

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
    /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/.test(file) &&
    typeof param === "string" &&
    /^[a-z][a-z0-9_]{0,62}$/.test(param)
  ) {
    out.file = file;
    out.fileParam = param;
  }
  return out;
}
