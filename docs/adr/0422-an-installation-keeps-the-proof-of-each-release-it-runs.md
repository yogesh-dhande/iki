# 0422. An installation keeps the proof of each release it runs

- Status: Accepted
- Date: 2026-12-27
- Amends [0360](0360-a-signed-installer-runs-iki-on-one-machine.md) (what the
  installer package carries and the installation keeps) and
  [0400](0400-a-one-machine-installation-runs-every-first-party-plugin.md)
  (the signed manifest that names the first-party images)

## Context

Each release signs its manifest with a keyless Sigstore signature: the
bundle `iki-release-manifest.json.sigstore.json` holds the release
workflow's short-lived certificate, the signature and the transparency log
entry that dates it. The manifest names the release's commit, its server
image and migration anchor, and the first-party server and worker images the
installer runs, with their plugin lock. The operator checks the installer
archive's attestation before extracting it
([ADR 0360](0360-a-signed-installer-runs-iki-on-one-machine.md)).

A regulated lab keeps an installation's records for many years. An
inspector reading them later asks which release produced them, and wants
proof that this release is the one Iki signed. The proof must still check
then, offline, with no service of Iki's or GitHub's.

## Decision

**The package carries the manifest's bundle.** Packaging puts the bundle
beside the manifest in the installer archive and refuses one that doesn't
sign this manifest's bytes. The release then checks the packaged pair with
cosign against the tag's release workflow identity, as it checks the
manifest when it signs it.

**Install and upgrade refuse a package without it.** Before anything changes,
both check that the bundle has a certificate and a transparency log entry
and signs exactly the package's manifest. The installer is Python's
standard library alone, so it checks what the bundle names. The operator's
attestation check of the archive establishes who built it, as before.

**The installation keeps the pair for every release it runs.** An install,
and each upgrade as it begins, writes the manifest and bundle, byte for
byte as published, read-only, to `/var/lib/iki-installer/releases/<tag>/`.
The installer never removes them. The timers' copy of the installer holds the current
release's pair. Every recovery point holds the pair of the release that
took it, so a point read back on another machine proves which release wrote
it. `install.py status` names the folder, and the install and upgrade
records give the bundle's SHA-256 beside the manifest's.

**The proof checks offline.** cosign 3.1 or later checks a kept pair with
Sigstore's trusted root (`--trusted-root`) and the release workflow's
identity at the tag, with no network. Sigstore keeps every certificate
authority and log key it has used in its root, so a later root still checks
an early release. The custodian keeps the root, which comes from Sigstore's
own update framework, never from the archive being checked. `iki-worker
verify` makes the same check with the root it was built with.

**Tests sign with a Sigstore of their own.** `scripts/ci/fake_sigstore.py`
makes a certificate authority, a certificate transparency log and a
transparency log with keys made when it runs. It signs a manifest as the
release workflow does and writes the bundle and the trusted root. The
installer tests and the installer drills sign their manifests with it.
`iki-release`'s tests check a manifest it signed against its root, and
refuse another tag's identity, another repository's, and a changed manifest.
cosign 3.1.6 accepts the same pair offline with that root. No test uses a
real Sigstore key or service.

## Consequences

- Positive: an installation, or any of its recovery points, shows years
  later which release ran, with proof a third party can check offline.
- Positive: a package whose manifest and bundle were separated or swapped
  is refused before it changes anything.
- Neutral: the kept files are a few kilobytes for each release.
- Negative: the custodian keeps Sigstore's trusted root, and cosign or
  `iki-worker`, with the release records.

## Alternatives considered

- **Verify the signature inside the installer.** Rejected: the installer
  is the standard library alone, and a Sigstore verifier written for it
  would be cryptographic code of Iki's own. cosign and `iki-release` are
  the verifiers Iki already ships with and documents.
- **Keep Sigstore's trusted root in the archive.** Rejected: a root taken
  from the archive it checks proves nothing about that archive.
