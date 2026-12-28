"""A Sigstore of the test's own: a certificate authority, a certificate transparency log and
a transparency log, each with a key made when it starts, and the trusted root that names
them. It signs a file as the release workflow's keyless signature does and writes the
bundle ``cosign sign-blob --bundle`` writes, so tests and the installer drills carry a
signed release manifest with no real Sigstore key or service.

    fake_sigstore.py FILE IDENTITY [--trusted-root PATH]

writes FILE.sigstore.json, signed as IDENTITY, and the trusted root that verifies it. cosign
and Iki's own verifier (worker/crates/iki-release) accept the pair offline, given that root.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import struct
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID, ObjectIdentifier

#: The OIDC issuer GitHub Actions' tokens name, as Fulcio records it.
ISSUER = "https://token.actions.githubusercontent.com"
#: Fulcio's extensions for the OIDC issuer (v1 raw, v2 DER), and the embedded SCT list.
OIDC_ISSUER_V1 = ObjectIdentifier("1.3.6.1.4.1.57264.1.1")
OIDC_ISSUER_V2 = ObjectIdentifier("1.3.6.1.4.1.57264.1.8")
EMBEDDED_SCTS = ObjectIdentifier("1.3.6.1.4.1.11129.2.4.2")
LOG = "rekor.test"


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def spki(key: ec.EllipticCurvePrivateKey) -> bytes:
    return key.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )


def der_length(size: int) -> bytes:
    if size < 0x80:
        return bytes([size])
    body = size.to_bytes((size.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(body)]) + body


def signed(key: ec.EllipticCurvePrivateKey, data: bytes) -> bytes:
    return key.sign(data, ec.ECDSA(hashes.SHA256()))


def canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def rfc3339(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


class FakeSigstore:
    def __init__(self, start: datetime | None = None) -> None:
        self.start = (start or datetime.now(UTC)) - timedelta(days=1)
        self.ca_key = ec.generate_private_key(ec.SECP256R1())
        self.ct_key = ec.generate_private_key(ec.SECP256R1())
        self.log_key = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name(
            [
                x509.NameAttribute(NameOID.ORGANIZATION_NAME, "test"),
                x509.NameAttribute(NameOID.COMMON_NAME, "test fulcio"),
            ]
        )
        usage = x509.KeyUsage(False, False, False, False, False, True, True, False, False)
        self.ca = (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(name)
            .public_key(self.ca_key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(self.start)
            .not_valid_after(self.start + timedelta(days=3650))
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .add_extension(usage, critical=True)
            .sign(self.ca_key, hashes.SHA256())
        )

    @staticmethod
    def key_id(key: ec.EllipticCurvePrivateKey) -> bytes:
        return hashlib.sha256(spki(key)).digest()

    def trusted_root(self) -> dict[str, object]:
        """The trusted root naming this Sigstore's authority and logs, as Sigstore's own
        ``trusted_root.json`` names the public instance's."""

        def log(url: str, key: ec.EllipticCurvePrivateKey) -> dict[str, object]:
            return {
                "baseUrl": url,
                "hashAlgorithm": "SHA2_256",
                "publicKey": {
                    "rawBytes": b64(spki(key)),
                    "keyDetails": "PKIX_ECDSA_P256_SHA_256",
                    "validFor": {"start": rfc3339(self.start)},
                },
                "logId": {"keyId": b64(self.key_id(key))},
            }

        ca = self.ca.public_bytes(serialization.Encoding.DER)
        return {
            "mediaType": "application/vnd.dev.sigstore.trustedroot+json;version=0.1",
            "tlogs": [log(f"https://{LOG}", self.log_key)],
            "certificateAuthorities": [
                {
                    "subject": {"organization": "test", "commonName": "test fulcio"},
                    "uri": "https://fulcio.test",
                    "certChain": {"certificates": [{"rawBytes": b64(ca)}]},
                    "validFor": {"start": rfc3339(self.start)},
                }
            ],
            "ctlogs": [log("https://ctfe.test", self.ct_key)],
            "timestampAuthorities": [],
        }

    def certificate(
        self, identity: str, key: ec.EllipticCurvePrivateKey, when: datetime
    ) -> x509.Certificate:
        """A short-lived signing certificate for ``identity``, as Fulcio issues one for a
        GitHub Actions token, with the log's SCT embedded."""
        serial = x509.random_serial_number()

        def builder() -> x509.CertificateBuilder:
            usage = x509.KeyUsage(True, False, False, False, False, False, False, False, False)
            return (
                x509.CertificateBuilder()
                .subject_name(x509.Name([]))
                .issuer_name(self.ca.subject)
                .public_key(key.public_key())
                .serial_number(serial)
                .not_valid_before(when - timedelta(seconds=30))
                .not_valid_after(when + timedelta(minutes=10))
                .add_extension(usage, critical=True)
                .add_extension(
                    x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CODE_SIGNING]), critical=False
                )
                .add_extension(
                    x509.SubjectAlternativeName([x509.UniformResourceIdentifier(identity)]),
                    critical=True,
                )
                .add_extension(
                    x509.UnrecognizedExtension(OIDC_ISSUER_V1, ISSUER.encode()), critical=False
                )
                .add_extension(
                    x509.UnrecognizedExtension(
                        OIDC_ISSUER_V2, b"\x0c" + der_length(len(ISSUER)) + ISSUER.encode()
                    ),
                    critical=False,
                )
            )

        # RFC 6962's precertificate entry: the certificate's TBS without the SCT list.
        tbs = builder().sign(self.ca_key, hashes.SHA256()).tbs_certificate_bytes
        stamp = struct.pack(">Q", int(when.timestamp() * 1000))
        issuer = hashlib.sha256(spki(self.ca_key)).digest()
        entry = b"\x00\x00" + stamp + b"\x00\x01" + issuer + len(tbs).to_bytes(3, "big") + tbs
        signature = signed(self.ct_key, entry + b"\x00\x00")
        sct = (
            b"\x00" + self.key_id(self.ct_key) + stamp + b"\x00\x00"
            + b"\x04\x03" + struct.pack(">H", len(signature)) + signature
        )  # fmt: skip
        listed = struct.pack(">H", len(sct) + 2) + struct.pack(">H", len(sct)) + sct
        scts = x509.UnrecognizedExtension(EMBEDDED_SCTS, b"\x04" + der_length(len(listed)) + listed)
        return builder().add_extension(scts, critical=False).sign(self.ca_key, hashes.SHA256())

    def bundle(
        self, artifact: bytes, identity: str, when: datetime | None = None
    ) -> dict[str, object]:
        """The bundle ``cosign sign-blob --bundle`` writes for ``artifact``: signed as
        ``identity`` at ``when``, its entry in the log with its inclusion proof."""
        when = when or datetime.now(UTC) - timedelta(minutes=1)
        key = ec.generate_private_key(ec.SECP256R1())
        certificate = self.certificate(identity, key, when)
        digest = hashlib.sha256(artifact).digest()
        signature = signed(key, artifact)
        pem = certificate.public_bytes(serialization.Encoding.PEM)
        body = canonical(
            {
                "apiVersion": "0.0.1",
                "kind": "hashedrekord",
                "spec": {
                    "data": {"hash": {"algorithm": "sha256", "value": digest.hex()}},
                    "signature": {"content": b64(signature), "publicKey": {"content": b64(pem)}},
                },
            }
        )
        index, integrated, log_id = 7, int(when.timestamp()), self.key_id(self.log_key)
        promise = {"body": b64(body), "integratedTime": integrated, "logID": log_id.hex()}
        promise["logIndex"] = index
        # A log of one entry: its root is the entry's leaf hash.
        root = hashlib.sha256(b"\x00" + body).digest()
        note = f"{LOG} - 1\n1\n{b64(root)}\n"
        line = b64(log_id[:4] + signed(self.log_key, note.encode()))
        return {
            "mediaType": "application/vnd.dev.sigstore.bundle.v0.3+json",
            "verificationMaterial": {
                "certificate": {
                    "rawBytes": b64(certificate.public_bytes(serialization.Encoding.DER))
                },
                "tlogEntries": [
                    {
                        "logIndex": str(index),
                        "logId": {"keyId": b64(log_id)},
                        "kindVersion": {"kind": "hashedrekord", "version": "0.0.1"},
                        "integratedTime": str(integrated),
                        "inclusionPromise": {
                            "signedEntryTimestamp": b64(signed(self.log_key, canonical(promise)))
                        },
                        "inclusionProof": {
                            "logIndex": "0",
                            "rootHash": b64(root),
                            "treeSize": "1",
                            "hashes": [],
                            "checkpoint": {"envelope": f"{note}\n\u2014 {LOG} {line}\n"},
                        },
                        "canonicalizedBody": b64(body),
                    }
                ],
            },
            "messageSignature": {
                "messageDigest": {"algorithm": "SHA2_256", "digest": b64(digest)},
                "signature": b64(signature),
            },
        }

    def sign(self, path: Path, identity: str) -> Path:
        """Write ``path``'s bundle beside it, as the release does."""
        bundle = path.with_name(f"{path.name}.sigstore.json")
        bundle.write_text(json.dumps(self.bundle(path.read_bytes(), identity)))
        return bundle


_tests: FakeSigstore | None = None


def sign_release(manifest: Path, repository: str = "example/iki") -> Path:
    """Sign a release manifest as ``repository``'s release workflow at the manifest's tag
    does, with one Sigstore for every test of a run."""
    global _tests
    if _tests is None:
        _tests = FakeSigstore()
    tag = json.loads(manifest.read_bytes()).get("tag", "v0.0.0")
    return _tests.sign(
        manifest, f"https://github.com/{repository}/.github/workflows/release.yml@refs/tags/{tag}"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("file", type=Path)
    parser.add_argument("identity")
    parser.add_argument("--trusted-root", type=Path)
    args = parser.parse_args()
    store = FakeSigstore()
    store.sign(args.file, args.identity)
    if args.trusted_root:
        args.trusted_root.write_text(json.dumps(store.trusted_root()))


if __name__ == "__main__":
    main()
