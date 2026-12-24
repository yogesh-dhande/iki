# Security policy

## Reporting a vulnerability

Please **do not** open a public issue, discussion or pull request for a
security problem.

Report it privately through GitHub's
[private vulnerability reporting](../../security/advisories/new).
Include what you found, how to reproduce it, and the impact you expect.

What to expect:

- We acknowledge your report within 3 business days.
- We send an initial assessment within 10 business days.
- We keep you updated until it is fixed, and credit you in the advisory unless
  you ask us not to.

We ask that you give us a reasonable time to release a fix before disclosing the
issue publicly. We will not take legal action against good-faith research that
follows this policy.

## Verifying what we publish

Images, charts and binaries are signed with Sigstore cosign and carry SLSA
build provenance and SBOM attestations. See
[docs/supply-chain.md](docs/supply-chain.md) for how to verify them.

## Supported versions

Iki has not had a release yet. Once it does, security fixes are released for:

- the newest minor release, until the next minor release ships;
- every supported long-term support (LTS) line, as point releases on that line.

A new LTS line starts each year, beginning with M1. Each line is supported for
24 months from its first release, and the date its support ends is in the
release notes of that first release. So at any time the supported LTS lines are
the newest line and, during its first 12 months, the line before it. A point
release carries security fixes and the dependency updates its line needs to stay
supported, and adds no features. A lab moves from one LTS line to the next in one
supported upgrade, without installing the releases between them. See
[ADR 0394](docs/adr/0394-an-lts-line-lasts-24-months-and-upgrades-to-the-next.md).
