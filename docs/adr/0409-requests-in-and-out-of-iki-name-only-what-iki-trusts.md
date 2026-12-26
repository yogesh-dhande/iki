# 0409. Requests in and out of Iki name only what Iki trusts

- Status: Accepted
- Date: 2026-12-25
- Amends: [0053](0053-runs-reach-the-internet-through-an-egress-proxy.md)
  (a `CONNECT` names a host in DNS's letters, digits and hyphens),
  [0084](0084-plugin-components-run-in-sandboxed-frames.md) (frames turn
  off DNS prefetching) and
  [0130](0130-outside-apis-are-approved-per-project-and-called-through-the-proxy.md)
  (a call goes to its API's own host at a path, with a key read as one line,
  and every action of the plugin keeps to the proxy)
- Builds on [0027](0027-rest-api-conventions-and-service-accounts.md) and
  [0155](0155-workers-and-runs-reach-only-the-server-storage-and-the-proxy.md)

## Context

Iki limits sign-ins, the anonymous API and setup by each client's address,
and records that address with each audited action. Behind a load balancer,
the address comes from `X-Forwarded-For`, which the client writes first and
each proxy appends to. Which entries to believe depends on who's in front of
Iki, and that differs by cloud: Google's load balancer appends the client's
address and then its own, and AWS's ALB appends the address it was reached
from.

A browser sends its session cookie on a top-level navigation from another
site (`SameSite=Lax`), so a link on any page can open Iki's API as the
person. Nothing is readable to that page, but what the API does on a `GET`,
such as an export, is recorded as theirs.

On the way out, the egress proxy adds an organization's key to a command's
call to an outside API. The key belongs to the API's own host and nowhere
else (ADR 0130). Hosts that reach an upstream proxy are written into its
`CONNECT` line, so they must be names and nothing more.

## Decision

### A client's address is the one Iki's own proxies saw

**`forwardedAllowIps` names the proxies in front of Iki, and nothing else.**
The web pods' server takes a request's client as the address nearest Iki in
`X-Forwarded-For` that isn't one of them. The value is required, and with
`https` the chart refuses `*`, `0.0.0.0/0` and `::/0`, which would let a
client choose its own address. Each way of running Iki gives its own:

| Where Iki runs              | The proxies trusted                                                                                                                      | What the client is                                                              |
| --------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------- |
| Google Cloud (`deploy/gcp`) | Google's front ends and health checkers (and the proxy-only subnet, for an internal load balancer), plus the load balancer's own address | The address before the load balancer's, which Google appends after the client's |
| AWS (`deploy/aws`)          | The ALB's subnets, where it reaches web pods from                                                                                        | The address the ALB appends, the one it was reached from                        |
| One machine (the installer) | k3s's pod network, where Traefik runs                                                                                                    | The address Traefik puts in place of whatever the client sent                   |
| A cluster of the lab's own  | Its ingress controller's pods or load balancer's addresses, which the operator gives                                                     | As that proxy reports it                                                        |

Each cloud's OpenTofu writes the value into its `helm_values`, from the same
ranges its NetworkPolicy admits to web pods, so the two can't drift. The
chart's tests run the server's own forwarded-header handling against each
cloud's header shape, with a forged first entry.

### The browser's session acts only for Iki's own pages

**A session-signed request to `/api/` that its browser marks
`Sec-Fetch-Site: cross-site` is refused** (`403`, `cross_site`), before
anything is done or recorded. Requests from Iki's pages (`same-origin`), a
sibling site (`same-site`) and the person's own navigation (`none`, or a
browser that sends no Fetch Metadata) work as before. A bearer token isn't
the browser's: its requests are unaffected. Event streams follow the same
rule.

### A key goes only to its API's own host

- **The API's request names its host.** The proxy sends `Host` as the API's
  host, the one its connection and TLS go to, whatever the command wrote. A
  request target that isn't a path (`origin-form`), such as an absolute URL
  or `*`, is refused (`400`) before anything is sent.
- **A key is read as one line of visible characters.** Whitespace around it,
  which pasting often adds, is dropped. A key holding a control character,
  or anything else a header can't carry, counts as not set: the action says
  the deployment hasn't set the key, and the call is refused.
- **A call that can't be sent says so in its own words.** What refused the
  request may quote its headers, the key among them, so none of its text
  reaches the command, the call's record, the run's page or a bundle.
- **Every action of the plugin keeps to the proxy.** `api-in-network` and
  `api-credential-is-secret` check each action against each of its plugin's
  APIs, whether or not the action lists them. And a lease never hands a
  command a plugin's API key or webhook secret, whatever its action
  declares.

### Hosts are names, at both ends

- **A `CONNECT` names a host in DNS's letters, digits and hyphens**: labels
  of up to 63, none starting or ending with a hyphen, at most 253 in all.
  Anything else is refused (`400`), so an upstream proxy reads exactly the
  name the action declared.
- **Frames turn off DNS prefetching.** Component and viewer frames are
  served with `X-DNS-Prefetch-Control: off`, so a browser looks up no name
  a frame's page mentions.

## Consequences

- Positive: rate limits, sign-in lockouts and the audit trail's client
  address hold behind every load balancer Iki ships with, and a cluster of
  the lab's own can't deploy with every address trusted by default.
- Positive: a page on another site can't make Iki record an export, or
  anything else, as the person.
- Positive: an organization's key reaches only its API's host, and only
  through `apis`, for every action of the plugin.
- Negative: a cluster of the lab's own must name its proxies before the
  chart renders. The chart says so, as it does for its other required
  values.
- Negative: on AWS with an internal ALB, the ALB's subnets are the private
  subnets, where pods also run. A pod there that reaches web pods through
  the ALB is a trusted proxy too; its requests carry a worker's or a run's
  token, which its own limits apply to.
- Negative: a link to an `/api/` address in another site's page or an email
  opens a refusal, not the download. Iki's own links go to its pages, which
  fetch from the API as `same-origin`.

## Alternatives considered

- **Take the n-th entry from the right of `X-Forwarded-For`.** It depends on
  how many proxies a deployment has, which changes with Cloud Armor, CDNs and
  an operator's own proxies; naming the proxies holds however many there are.
- **Trust only Google's front ends on Google Cloud.** The load balancer adds
  its own address last, so every client would be the load balancer, and each
  per-address limit one limit for everyone.
- **The VPC's range on AWS.** The ALB's subnets are narrower and are what
  web pods already admit; with an internet-facing ALB they hold no pods.
- **Refuse `same-site` too.** Sibling sites under one domain are usually the
  lab's own, and a lab that serves Iki beside its other tools links between
  them.
