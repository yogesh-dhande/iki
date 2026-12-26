# 0191. Web components are published by entry point

- Status: Accepted (amended by [0403](0403-a-releases-packages-are-published-from-tag-only-environments.md): npm packages publish from the `npm` environment)
- Date: 2026-11-22
- Extends [0084](0084-plugin-components-run-in-sandboxed-frames.md).
- Amended: 2026-11-23 — the primer checks and the plasmid plugin compute the same
  temperature from the same source (see [One implementation of a measurement](#one-implementation-of-a-measurement))

## Context

A developer making an instrument schedule should be able to display the calendar with
their own booking data. Today its input is an Iki query result, and changing month asks
the plugin host to refine that query. The docs site also needs the controls, typography
and themes used on the corresponding Iki pages.

## Decision

Ship two Apache-2.0 npm packages with each Iki release. Scientific components and
computations belong in `@ikisci/science`. Design tokens, Inter and shared interface
components belong in `@ikisci/ui`. Inter retains its upstream font licence.

All npm packages, including [`@ikisci/component`](0286-the-component-package-is-the-frame-protocols-one-source.md),
use the same dist-tag for the dry run and publication. Prereleases use `next` so
that an install without a version continues to get the stable release on `latest`.

Each component registers a custom element from its own ES module, accepts ordinary
data and reports user interaction with DOM events. An application owns its reads,
writes and navigation. Calculations and file readers have separate function entries.
Public subpaths have TypeScript declarations and a compressed byte budget which
includes their dependencies and assets. Importing a calendar or a map must work
independently of the structure viewer, depiction engine and their assets.

Iki adapters translate between the public contract and the app or plugin bridge.
A plugin ships its adapter and renderer in one checked-in, reproducible JavaScript
bundle. That file goes through the existing digest check and iframe policy. For
server-rendered HTML the UI package and Django serve the same styles and font files.

### One implementation of a measurement

The temperature reported for an unmodified oligo must agree in an action result, a
Python check and a browser selection. The fixed-condition calculation and rounding
live in the Rust source behind `iki-wasm`. The full module exposes it alongside the
file readers. The DNA action ships a small module compiled from the same source so
an isolated worker can measure a supplied sequence without a service call.

That source, `worker/crates/iki-wasm/src/oligo.rs`, is also where the primer checks
and the plasmid plugin get the temperature (ADR 0201). Their `thermodynamics` reads
its stacks, initiation, symmetry term, salt term and rounding from it, so the
measurement, a primer's checks under `Conditions::PRIMER` and a primer alone in the
plasmid plugin are one calculation. It needs nothing beyond `core`, which keeps the
small module small enough to translate. The tests hold every module, and the browser's
translation, to the temperatures recorded for 21,360 oligos in
`server/tests/data/melting_temperatures.json`.

Git tracks the Rust source and the expected SHA-256 digest of the **Linux x86-64**
build. Updating that digest builds the server image’s `wasm` stage for `linux/amd64`
with the pinned Rust toolchain. The initial canonical module was 11,925 bytes with
SHA-256 `b33f7080ac30ed6de1a6acd51927709adc1ce486695b434ea953e0205ad83371`.
A reviewer can rebuild the pinned revision on that platform and compare its digest
with the module extracted from the deployed archive. [DNA plugin digest](../../plugins/dna/data/oligo-measurement.wasm.sha256)

The worker release runs on Linux x86-64. There the deployment CLI requires a digest
match before placing the module in a downloadable archive or worker image. On other
hosts the CLI requires the module and reports why it skips the digest comparison.
Rust can ship different precompiled WebAssembly standard-library bytes for different
compiler hosts. A developer’s local cluster takes its module from the canonical
Docker stage.

The selection viewer needs a synchronous result on the page. Its build translates
that small module to JavaScript, which keeps the page within its existing content
security policy. Build checks regenerate the artifacts, and tests compare their
answers with the Python reference, including undefined measurements. The
public restriction-map functions accept cut positions and paired intervals already
identified by the caller. Site discovery continues to run in the plasmid action.

### Third-party notices in the science package

The npm build collects the licence texts for the Rust libraries Cargo compiles into
the parser module. The crates.io archive for `cel 0.16.1` declares MIT in its
manifest and omits the upstream workspace's licence file. Iki retains that file
verbatim. The build verifies the crate's recorded source revision and the retained
file's SHA-256, then includes its full text and source URL in `dist/licenses/rust-wasm.txt`.
This works offline. Updating the dependency requires reviewing the notice again.
[Upstream licence at the packaged revision](https://github.com/cel-rust/cel-rust/blob/0a64e8e33005a12674039a154d73db1a005f7eab/LICENSE)

## Consequences

A consumer can try each component with the data in its story and load just the entries
used on a page. Browser-only entries can be loaded after mount in a server-rendered
application. A change to an element's public contract affects ordinary npm consumers
as well as Iki's adapters. The release builds both packages from the same tag.

A Firefox test clicked the sidebar’s New project link and remained on Home.
Investigating the failed test showed that an empty saved-search response could
redraw the plus icon between pointer-down and pointer-up. The link stayed in place,
but Firefox lost the click when its original SVG path was removed. Navigation
components therefore retain each continuing control and its descendants during
refreshes, updating labels, attributes and paths in place. The browser regression
holds the pointer on the path while the response arrives, then releases it at the
same coordinates.
