# 0351. Wake web through a readiness-gated route

- Status: Proposed
- Date: 2026-12-03
- Refines: [0014](0014-kubernetes-only-deployment.md), [0098](0098-metrics-dashboards-and-alerts.md), [0347](0347-recovery-reconciles-outside-effects-before-dispatch.md)

## Context

An idle deployment may have no web pods. Incoming HTTP requests need a route that
works without a ready Iki endpoint and preserves the deployment's public origin.
Schedules, maintenance and backup observation still run while web is idle.

## Decision

The chart can start web at zero. An operator-managed HTTP activator owns the web
Deployment's scale subresource. Each public host maps to a specific web Service
and Deployment in the same release. The route waits for a ready Service endpoint
up to a fixed deadline and limits pending requests. It forwards the original
request once, preserving its host, path, query, body, cookies and authorization.
A readiness deadline returns a retryable response before forwarding the request.

Route timing and request activity are observed at the activator. Health checks
for the ingress terminate at the activator so they can succeed without waking
Iki. Administrative recovery fences the activator before shutting down the
deployment. The web pod uses the same readiness checks, service account,
credentials and write admission on every start.

## Consequences

The operator runs and monitors an HTTP activator and its scaling controller.
Cold requests wait for a ready web pod. The deadline limits that wait when a
pod cannot start.
