/**
 * A project's Stock page (ADR 0190) against a fake API: each catalogue declares its own
 * shortcuts to order and receive stock, and the page offers only the ones it declared.
 */

import type { Schemas } from "@ikisci/sdk";
import { screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { renderApp, withTypes } from "./entity-fixtures";
import { ACTION } from "./run-fixtures";
import { answer, page, project } from "./test-server";

const PROJECT = project();
const BASE = `/api/v1/projects/${PROJECT.id}/stock`;

const NONE: Schemas["StockActions"] = { order: null, receive: null, receive_unordered: null };
const SUPPLIES: Schemas["StockActions"] = {
  order: "acme/supplies.record_purchase",
  receive: "acme/supplies.check_in_boxes",
  receive_unordered: null,
};

function item(
  n: number,
  name: string,
  actions: Schemas["StockActions"] | null,
): Schemas["StockSummary"] {
  return {
    id: `00000000-0000-7000-8000-0000000c000${String(n)}`,
    hrid: `CSUP-00000${String(n)}`,
    name,
    unit: "1",
    threshold: "4",
    physical: "6",
    stored: "6",
    available: "3",
    low: true,
    outstanding_packs: 2,
    time_zone: "America/Los_Angeles",
    today: "2026-12-10",
    actions,
  };
}

function order(
  n: number,
  reference: string,
  stock: Schemas["StockSummary"],
  actions: Schemas["StockActions"] | null,
): Schemas["OpenOrder"] {
  return {
    id: `00000000-0000-7000-8000-0000000d000${String(n)}`,
    hrid: `SPU-00000${String(n)}`,
    order_reference: reference,
    item_id: stock.id,
    item_hrid: stock.hrid,
    item_name: stock.name,
    ordered_packs: 3,
    received_packs: 1,
    outstanding_packs: 2,
    actions,
  };
}

function action(name: string): Schemas["ActionOut"] {
  return { ...ACTION, name, plugin: name.split(".")[0] ?? "", label: name };
}

function onStock(items: Schemas["StockSummary"][], orders: Schemas["OpenOrder"][]) {
  withTypes();
  answer("GET /api/v1/projects", page([PROJECT]));
  answer(`GET /api/v1/projects/${PROJECT.id}/members`, page([]));
  answer(
    "GET /api/v1/actions",
    page([action(SUPPLIES.order ?? ""), action(SUPPLIES.receive ?? "")]),
  );
  answer(`GET ${BASE}/items`, page(items));
  answer(`GET ${BASE}/orders`, page(orders));
}

function runOf(link: HTMLElement) {
  const url = new URL(link.getAttribute("href") ?? "", "http://iki.test");
  return {
    path: url.pathname,
    action: url.searchParams.get("action"),
    entities: url.searchParams.get("entities"),
  };
}

describe("a project's stock", () => {
  it("offers the shortcuts a lab's own catalogue declares", async () => {
    const filters = item(1, "Syringe filters, 0.22 µm", SUPPLIES);
    const tips = item(2, "Pipette tips, 200 µL", NONE);
    onStock([filters, tips], [order(1, "PO 42", filters, SUPPLIES), order(2, "PO 43", tips, NONE)]);
    await renderApp("/projects/kinase-atlas/stock/");

    const catalogue = await screen.findByRole("table", { name: "Catalogue stock" });
    const declared = within(catalogue).getByRole("row", { name: /Syringe filters/ });
    expect(runOf(within(declared).getByRole("link", { name: "Place order" }))).toEqual({
      path: "/projects/kinase-atlas/runs/new/",
      action: "acme/supplies.record_purchase",
      entities: "CSUP-000001",
    });
    // The catalogue declares no way to receive stock without an order.
    expect(within(declared).queryByRole("link", { name: "Receive without an order" })).toBeNull();
    const undeclared = within(catalogue).getByRole("row", { name: /Pipette tips/ });
    expect(within(undeclared).queryAllByRole("link", { name: /order/ })).toHaveLength(0);

    const orders = screen.getByRole("table", { name: "Open orders" });
    const headers = within(orders).getAllByRole("columnheader");
    expect(headers.map((h) => h.textContent)).toEqual([
      "Order",
      "Item",
      "Ordered packs",
      "Received packs",
      "Outstanding packs",
      "Actions",
    ]);
    const receivable = within(orders).getByRole("row", { name: /PO 42/ });
    expect(runOf(within(receivable).getByRole("link", { name: "Receive delivery" }))).toEqual({
      path: "/projects/kinase-atlas/runs/new/",
      action: "acme/supplies.check_in_boxes",
      entities: "SPU-000001",
    });
    // A line whose catalogue declares no receipt keeps its columns aligned with an empty cell.
    const other = within(orders).getByRole("row", { name: /PO 43/ });
    const cells = within(other).getAllByRole("cell");
    expect(cells).toHaveLength(headers.length - 1);
    expect(cells.at(-1)).toBeEmptyDOMElement();
  });

  it("offers no shortcuts when the catalogue declares none", async () => {
    const tips = item(2, "Pipette tips, 200 µL", null);
    onStock([tips], [order(2, "PO 43", tips, null)]);
    await renderApp("/projects/kinase-atlas/stock/");

    const catalogue = await screen.findByRole("table", { name: "Catalogue stock" });
    const row = within(catalogue).getByRole("row", { name: /Pipette tips/ });
    expect(
      within(row).getByRole("button", { name: "Show lots for Pipette tips, 200 µL" }),
    ).toBeVisible();
    expect(within(row).queryAllByRole("link", { name: /order/ })).toHaveLength(0);

    const orders = screen.getByRole("table", { name: "Open orders" });
    expect(within(orders).queryByRole("columnheader", { name: "Actions" })).toBeNull();
    expect(within(orders).queryByRole("link", { name: "Receive delivery" })).toBeNull();
    expect(within(orders).getAllByRole("columnheader")).toHaveLength(5);
  });
});
