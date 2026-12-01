/**
 * An enum's values read as its type words them (`value_labels`), wherever the app shows one:
 * a record's value, a form's and a filter's choices, a filter's chip, a grid's sort, and a
 * run's params. Never the value as it's stored, as a stability result's `oos` once read.
 */

import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { valueLabel, valueText } from "./entities";
import { field } from "./entity-fixtures";
import { FieldInput } from "./entity-inputs";
import { optionLabel } from "./filters";
import { filterWords } from "./pages/entity-filters";

/** A test result's outcome and conformance, as the qc plugin's TestResult group has them. */
const OUTCOME = field({
  name: "outcome",
  label: "Outcome",
  type: "enum",
  values: ["pass", "oos"],
  value_labels: { pass: "Pass", oos: "Out of specification" },
});
const CONFORMS = field({
  name: "result",
  label: "Conforms",
  type: "enum",
  values: ["conforms", "does_not_conform"],
  value_labels: { conforms: "Conforms", does_not_conform: "Does not conform" },
});
const MARKERS = field({
  name: "markers",
  label: "Selection markers",
  type: "list",
  items: "enum",
  values: ["neomycin_g418", "ura3"],
  value_labels: { neomycin_g418: "Neomycin (G418)", ura3: "URA3" },
});

describe("an enum's values", () => {
  it("read as the type words them on a record, in a grid and in a revision's changes", () => {
    expect(valueText(OUTCOME, "pass")).toBe("Pass");
    expect(valueText(OUTCOME, "oos")).toBe("Out of specification");
    expect(valueText(CONFORMS, "does_not_conform")).toBe("Does not conform");
    expect(valueText(MARKERS, ["neomycin_g418", "ura3"])).toBe("Neomycin (G418), URA3");
  });

  it("read as stored only when the type no longer has the value", () => {
    expect(valueLabel(OUTCOME, "retired")).toBe("retired");
  });

  it("are offered by their labels in a form, keeping the values to send", () => {
    render(
      <FieldInput
        field={OUTCOME}
        type={{ values_schema: {} }}
        types={[]}
        draft=""
        onChange={() => undefined}
        projectId="00000000-0000-7000-8000-000000000001"
      />,
    );
    const choice = screen.getByRole("combobox", { name: /^Outcome/ });
    const options = within(choice).getAllByRole("option");
    expect(options.map((o) => [o.getAttribute("value"), o.textContent])).toEqual([
      ["", "Not set"],
      ["pass", "Pass"],
      ["oos", "Out of specification"],
    ]);
  });

  it("are said by their labels in a filter's chip and its choices", () => {
    expect(optionLabel(OUTCOME, "oos")).toBe("Out of specification");
    expect(filterWords({ key: 1, field: "outcome", op: "eq", draft: "oos" }, [OUTCOME])).toBe(
      "Outcome is Out of specification",
    );
    expect(filterWords({ key: 2, field: "markers", op: "has", draft: "ura3" }, [MARKERS])).toBe(
      "Selection markers has URA3",
    );
  });
});
