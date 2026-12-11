/** The step of a notebook entry that a form was opened from, in the form's address
 * (ADR 0335): shared by the run form and the new-record form. */

export const UUID = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;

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
