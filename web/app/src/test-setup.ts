import "@testing-library/jest-dom/vitest";
import { cleanup, configure } from "@testing-library/react";
import { afterEach, beforeEach } from "vitest";

import { resetActivity } from "./activity";
import { queryClient, resetSignedOut } from "./api";
// What each write refreshes, as the app declares it.
import "./refreshes";
import { answer, CORE_FORMATS, page, resetApi, serverFetch } from "./test-server";

// The app's API client calls whatever `fetch` is at the time: here, a fake API.
globalThis.fetch = serverFetch;
// jsdom doesn't scroll; the router restores scroll positions.
window.scrollTo = () => undefined;
// The tests drive whole pages as people do, typing key by key: on a busy machine (CI, or
// checks running side by side) a page can take longer than findBy's default second to
// appear. A page that never appears still fails, after five seconds.
configure({ asyncUtilTimeout: 5000 });

beforeEach(() => {
  answer("GET /api/v1/formats", page(CORE_FORMATS));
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
});
