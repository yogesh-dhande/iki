import "@testing-library/jest-dom/vitest";
import { loadParsers, type Parsers } from "@ikisci/science/parsers";
import { cleanup, configure } from "@testing-library/react";
import { readFile } from "node:fs/promises";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { afterEach, beforeEach, vi } from "vitest";

import { resetActivity } from "./activity";
import { queryClient, resetSignedOut } from "./api";
import { resetJustMade } from "./notebook";
import { answer, CORE_FORMATS, page, resetApi, serverFetch, UPLOAD_LIMITS } from "./test-server";

// jsdom has no Web Worker. Run the same working-table export on the test thread.
vi.mock("./apps", async (original) => {
  const real = await original<typeof import("./apps")>();
  let parsers: Promise<Parsers> | undefined;
  async function working(request: string): Promise<unknown> {
    parsers ??= readFile(resolve(dirname(fileURLToPath(import.meta.url)), "../wasm/iki_wasm.wasm"))
      .then((bytes) => WebAssembly.compile(new Uint8Array(bytes)))
      .then(loadParsers);
    return JSON.parse((await parsers).requestJson("working", request)) as unknown;
  }
  return {
    ...real,
    expressionRenderer: () => Object.assign(real.expressionRenderer(), { working }),
  };
});

// The app's API client calls whatever `fetch` is at the time: here, a fake API.
globalThis.fetch = serverFetch;
// jsdom doesn't scroll; the router restores scroll positions, and pages bring what they
// focus into view.
window.scrollTo = () => undefined;
Element.prototype.scrollIntoView = () => undefined;
// The tests drive whole pages as people do, typing key by key: on a busy machine (CI, or
// checks running side by side) a page can take longer than findBy's default second to
// appear. A page that never appears still fails, after five seconds.
configure({ asyncUtilTimeout: 5000 });

beforeEach(() => {
  answer("GET /api/v1/formats", page(CORE_FORMATS));
  answer("GET /api/v1/uploads/limits", UPLOAD_LIMITS);
  document.head.innerHTML =
    '<meta name="csrf-token" content="test-csrf-token">' +
    '<meta name="iki-organization" content="Example Bio">';
});

afterEach(() => {
  cleanup();
  queryClient.clear();
  resetApi();
  resetSignedOut();
  resetActivity();
  resetJustMade();
});
