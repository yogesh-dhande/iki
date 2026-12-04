"""Software WebAuthn authenticator for test enrollment and signing."""

from hashlib import sha256
from secrets import token_bytes
from typing import Any
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from fido2.cose import ES256
from fido2.utils import websafe_decode, websafe_encode
from fido2.webauthn import (
    Aaguid,
    AttestationObject,
    AttestedCredentialData,
    AuthenticatorData,
    CollectedClientData,
)


class VirtualPasskey:
    def __init__(self, origin: str) -> None:
        self.origin = origin
        self.rp_hash = sha256((urlsplit(origin).hostname or "").encode()).digest()
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.public = AttestedCredentialData.create(
            Aaguid.NONE,
            token_bytes(32),
            ES256.from_cryptography_key(self.key.public_key()),  # type: ignore[no-untyped-call]
        )
        self.handle: str | None = None
        self.counter = 0

    def register(self, options: dict[str, Any]) -> dict[str, Any]:
        self.handle = options["user"]["id"]
        client_data = self._client("webauthn.create", options)
        auth = AuthenticatorData.create(
            self.rp_hash,
            AuthenticatorData.FLAG.UP | AuthenticatorData.FLAG.UV | AuthenticatorData.FLAG.AT,
            self.counter,
            self.public,
        )
        attestation = AttestationObject.create("none", auth, {})
        return self._response(client_data, attestationObject=websafe_encode(attestation))

    def assert_key(
        self,
        options: dict[str, Any],
        *,
        verified: bool = True,
        origin: str | None = None,
        cross_origin: bool = False,
    ) -> dict[str, Any]:
        self.counter += 1
        client_data = self._client("webauthn.get", options, origin, cross_origin)
        flags = AuthenticatorData.FLAG.UP
        if verified:
            flags |= AuthenticatorData.FLAG.UV
        auth = AuthenticatorData.create(self.rp_hash, flags, self.counter)
        signature = self.key.sign(bytes(auth) + client_data.hash, ec.ECDSA(hashes.SHA256()))
        return self._response(
            client_data,
            authenticatorData=websafe_encode(auth),
            signature=websafe_encode(signature),
            userHandle=self.handle,
        )

    def _client(
        self,
        operation: str,
        options: dict[str, Any],
        origin: str | None = None,
        cross_origin: bool = False,
    ) -> CollectedClientData:
        return CollectedClientData.create(
            operation, websafe_decode(options["challenge"]), origin or self.origin, cross_origin
        )

    def _response(self, client_data: CollectedClientData, **response: str | None) -> dict[str, Any]:
        encoded_id = websafe_encode(self.public.credential_id)
        return {
            "id": encoded_id,
            "rawId": encoded_id,
            "type": "public-key",
            "response": {"clientDataJSON": websafe_encode(client_data), **response},
        }
