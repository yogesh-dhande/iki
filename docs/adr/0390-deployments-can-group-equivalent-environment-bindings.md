# 0390. Deployments can group equivalent environment bindings

- Status: Accepted
- Date: 2026-12-12
- Refines: [ADR 0040](0040-action-and-environment-manifests.md)

## Context

A deployment often runs several plugin environments on the same compute
templates with the same priorities. The setup repeats a full binding
document for each environment. The list of environments matters because
adding a plugin requires an explicit decision about where its code can run.

## Decision

An `EnvironmentBinding` can name one `environment` or list explicitly
qualified `environments` that share its templates, priorities, and
self-hosted labels. Each qualified name can appear in one binding in a
compute file. A group with a repeated name or a binding that overlaps a
group is refused.

The compiler expands a group into one binding per member before the
existing placement checks. Every member's installed declaration, tier,
resources, volumes, and self-hosted labels are checked individually.
The compiled compute map and runtime placement rules stay the same.
A dev overlay can replace the binding of one member while its peers keep
their bindings.

## Consequences

Administrators can change a shared policy in one place and review the exact
list of environments affected. Plugins added later need an explicit
environment binding. Existing compute files retain their meaning.
