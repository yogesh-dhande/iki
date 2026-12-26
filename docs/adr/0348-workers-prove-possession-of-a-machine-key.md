# 0348. Workers prove possession of a machine key

- Status: Accepted
- Date: 2026-12-03
- Amended by [0404](0404-org-roles-reach-project-data-only-with-a-second-person.md): only the operator's tokens approve workers unattended
- Amends: [0112](0112-self-hosted-workers-belong-to-teams.md)
- Refines: [0060](0060-workers-update-themselves-to-signed-releases.md),
  [0155](0155-workers-and-runs-reach-only-the-server-storage-and-the-proxy.md)

## Context

Registration decides which projects a machine can serve. A credential copied
from a worker's state file could exercise that reach until an administrator
revoked it. An instrument PC can remain installed for years, and its owner may
change more often than the software.

## Decision

Registration retains the existing role, project, label, and collector scopes.
A worker generates a P-256 key and sends its public JWK. The bootstrap token
is read from a file or the environment. The worker signs the registration
method, URL, token hash, and body hash. A repeated signed enrollment for the
same key and registration returns the existing record.

A new registration waits for a Compute Admin. The admin can compare the
RFC 7638 fingerprint shown in Iki with the fingerprint printed by the
machine, then approve, reject, or approve the pending entries from one token.
A batch names the entries the admin compared, so a machine that registers
meanwhile waits for its own comparison. Each approval, rejection, release
from quarantine and revocation records the admin's reason.
A registration token can explicitly approve its workers automatically.
The provisioner approves the identity of a machine it launched for an
authorized run. Both decisions are audited.

The worker exchanges a signed assertion for a five-minute access token. A
request also carries a DPoP proof tied to its method, URL, and token hash.
Proof identifiers expire and are spent once in the deployment's shared
database. The server checks approval, capability, the current key, and
revocation whenever it accepts a request. A rotation requires signatures
from both keys. The worker records the replacement before requesting the
switch and can recover if the server committed the change before it received
the response.

Windows uses a CNG Platform Crypto Provider key when it can and a
user-scoped DPAPI-protected key otherwise. macOS uses the worker account's
Keychain. On Linux a usable TPM2 and its tools keep the private component
in TPM-wrapped material. A Linux worker without that provider keeps the
private key in a 0600 state file. An ephemeral process keeps its key in
memory. The Windows service package installs the instrument worker under
a dedicated virtual service account.

Admins may trust an exact OIDC issuer, audience, and workload subject under
a worker registration's scope. The server reads only the configured key
set and verifies the workload's assertion at enrollment and refresh.
Deployments that require device certificates terminate mTLS at an ingress
that verifies the deployment CA and forwards the verified certificate
over a protected server connection. Iki binds the certificate's fingerprint
to the registration.

An Organization Admin can bound the number of approved self-hosted workers.
The cap defaults to off. Registration and approval share an admission lock.
Lowering the cap leaves previously approved workers and their attempts in
place. A silent worker can be quarantined, and a key heard from
two host identifiers in the same contact window is flagged for review.

## Consequences

Existing bearer registrations must enroll again. A worker's registration
state identifies its server and key, and its access token is held in memory.
An administrator who revokes a federation also ends the use of access tokens
from that federation. Self-hosted capabilities remain separate from compute
permissions for workers that only collect files.

Install options and prerequisites are in the [worker guide](../../worker/README.md).
The proof formats follow [RFC 7523](https://www.rfc-editor.org/rfc/rfc7523),
[RFC 7638](https://www.rfc-editor.org/rfc/rfc7638), and
[RFC 9449](https://www.rfc-editor.org/rfc/rfc9449).
