# 0398. MCP tools come in areas, and a deprecated tool stays through an LTS line

- Status: Accepted
- Date: 2026-12-25
- Builds on [0013](0013-agents-via-mcp-oauth-approvals.md),
  [0049](0049-mcp-tools-call-the-rest-api.md),
  [0383](0383-plugin-contracts-keep-their-meaning-across-releases.md) and
  [0394](0394-an-lts-line-lasts-24-months-and-upgrades-to-the-next.md)

## Context

People bring their own agent to Iki through its MCP server (ADR 0013).
Each tool is a thin layer over a REST endpoint (ADR 0049), and the server
has about 170 of them, from searching records to setting the worker fleet's
limit. A client that lists every tool puts every description in the
model's context on every request, alongside the other servers the person
uses. Some clients cap it: VS Code refuses more than 128 tools in a
request and asks the person to deselect some. A lab's agent mostly finds,
reads and changes records and starts runs, and needs notebooks, review,
inventory or administration only for some work.

Tool names are also a public contract. People's agent skills, prompts and
scripts name them, so a tool can't simply be renamed or dropped. REST
operations already say when they're deprecated (ADR 0293), and plugin
contracts keep a preceding form through an LTS line (ADR 0383, ADR 0394).
MCP tools need the same kind of promise.

The MCP specification, revision 2026-07-28, says what a server may vary.
Its tool list may vary by the authorization presented on a request, and
it must not vary per connection or as a side effect of other requests. A
server may notify clients that opened a `subscriptions/listen` stream when
its list changes. Results carry `_meta`, whose keys a vendor prefixes with
a reversed domain it owns.

## Decision

**Tools come in areas.** `server/src/iki_server/mcp/catalogue.json` puts
every tool in one area, named for the work a lab does:

| Area          | What it's for                                                        | Listed by default |
| ------------- | -------------------------------------------------------------------- | ----------------- |
| `entities`    | Records, their history, lineage and impact, files and record exports | Yes               |
| `runs`        | Actions, runs, batches and workflows                                 | Yes               |
| `notebooks`   | Notebook entries, their drafts, references, files and result tables  | No                |
| `protocols`   | Protocols and notebook templates, and starting entries from them     | No                |
| `review`      | Review assignments, signatures, holds and inspection exports         | No                |
| `comments`    | Comment threads                                                      | No                |
| `folders`     | Folders and placements                                               | No                |
| `inventory`   | Amounts, draws, transfers and aliquots                               | No                |
| `requests`    | Requests to core facilities and other services                       | No                |
| `instruments` | Instrument file collection rules and what they collected             | No                |
| `apps`        | Apps, views and dashboards                                           | No                |
| `admin`       | Teams, lab roles, the worker fleet, backup health and usage          | No                |

**The address chooses the areas.** A client connected to `/mcp` lists the
default areas, about 50 tools. `/mcp?areas=notebooks,review` adds those
areas, and `/mcp?areas=all` lists every tool. An unknown name is refused
with a 400 that lists the areas. The person configures the address once in
their client, so each address is one fixed list, as the specification
requires. The query isn't part of the OAuth resource: a token for `/mcp`
serves every address, and a token for an address with a query serves the
tools' API calls as one for `/mcp` does.

**Areas choose what's listed, not what's allowed.** Every tool answers at
every address. The person's roles and the scopes they granted decide what
an agent may do, at each call, as before. Each listing names its area in
`_meta["org.ikisci/area"]`.

**`list_tool_areas` says what's elsewhere.** It's in the `entities` area, so
every client lists it. It lists each tool’s REST operation IDs (ADR 0427).
It gives each area's description and tools, whether
this address lists it, and the address that adds it. An agent that needs
an unlisted area tells the person which address to use. The server's
instructions point agents to it.

**A tool retires through a deprecation.** A tool keeps its name and its
area, and its arguments keep their meaning. A tool that's replaced gets
`deprecated` (the release that deprecates it) and `use` (what replaces it)
in its row. It stays listed. Its description starts with the notice, and
its listing, its every answer and `list_tool_areas` carry it under
`_meta["org.ikisci/deprecation"]`: `deprecated_in`, `use`, `removed_in`
and `kept_until`. An answer's text starts with the notice too, so a model
that reads only text sees it.

**It stays through an LTS line.** A deprecated tool stays through the end
of the first LTS line that includes its deprecation, the window ADR 0383
gives a plugin contract's preceding reader. That line is supported for 24
months (ADR 0394), so a lab on it keeps the tool for at least 24 months,
and the tool goes in the next LTS line at the earliest. The row's
`removed` gives the release it goes in once that's decided, and the row
stays once it's gone. Area names follow the same rule.

**Tests hold the rule.** The server refuses to start with a tool that has
no row, a row in no area, or a row whose tool is gone without a removal
release. A test refuses a tool that's gone before its deprecation has
lasted the window, measured against the LTS lines the release anchors
record (ADR 0394), and a tool still there after its removal release. Before
the first LTS line nothing has been promised, so a tool and its row may go
together. From the first LTS line on, `catalogue.json` never loses a row.

## Consequences

- Positive: a client lists about a third of the tools by default, well
  inside the limits clients set, and every tool stays reachable through a
  documented address.
- Positive: tool names become a contract with a stated window, the same
  one plugin authors plan against.
- Positive: a client that reads `_meta`, and a model that reads text, both
  learn of a deprecation with its replacement before the tool goes.
- Negative: a person who needs an area outside the defaults changes the
  address in their client, and their agent reconnects.
- Negative: area names are a public contract too, and each new tool needs a
  row in `catalogue.json`.
- Negative: a deprecated tool depends on its REST endpoint for its whole
  window.

## Alternatives considered

- **A tool that turns areas on, with a list-changed notification.** An
  agent would turn on an area mid-conversation, as some servers' dynamic
  toolsets do. Revision 2026-07-28 forbids a list that changes as a side
  effect of other requests, and Iki's server keeps no connection state.
- **A request header that names areas.** Every client that takes a server
  takes its address, and not every one lets a person set a header.
- **A server per area, each at its own address.** A person using three areas
  would sign in, and have the app approved, three times.
- **Listing only what the token's scopes allow.** The specification allows
  it. A tool's scope is the REST endpoint's, which also weighs the person's
  roles and the deployment, so a listing by scope alone would hide tools the
  person can use. A tool that's listed and refused also says why.
- **Leaving it to clients' tool search.** Claude Code and VS Code can defer
  or group tools, and they still work with `?areas=all`. Other clients put
  every listed tool in context.
- **The experimental variants extension (SEP-2053).** It lets a server offer
  several variants of itself. It's experimental and not an accepted
  extension, and no SDK implements it yet.
