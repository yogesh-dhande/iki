"""How Iki reaches its mail server: Django's SMTP backend, with the mail server's own CA.

``IKI_EMAIL_CA_FILE`` names a CA bundle for a relay whose certificate an internal CA signs.
Iki then trusts that bundle for it instead of the public CAs, as it does for the database
(``IKI_DB_SSLROOTCERT``) and the store (``IKI_FILES_CA_BUNDLE``).
"""

from __future__ import annotations

import ssl
from functools import cached_property

from django.conf import settings
from django.core.mail.backends import smtp


def tls_context() -> ssl.SSLContext:
    """The TLS context for the mail server: its CA if one is given, else the public ones."""
    return ssl.create_default_context(cafile=settings.IKI_EMAIL_CA_FILE or None)


class EmailBackend(smtp.EmailBackend):
    @cached_property
    def ssl_context(self) -> ssl.SSLContext:
        if self.ssl_certfile or self.ssl_keyfile:
            return super().ssl_context
        return tls_context()
