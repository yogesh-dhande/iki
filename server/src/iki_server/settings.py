"""Django settings for the Iki server.

All configuration comes from environment variables prefixed with ``IKI_``,
so the same image runs in every deployment. Defaults are the secure choice:
anything that weakens security (``IKI_DEBUG``, plain HTTP) must be turned on
explicitly. Required values have no default and fail fast at startup.
"""

import ipaddress
import json
import os
import re
import sys
from importlib.util import find_spec
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import environ
from django.utils.csp import CSP

from iki_server import __version__
from iki_server.core.crypto import validate_keys as validate_encryption_keys
from iki_server.observability.logging import configure_logging
from iki_server.runs.machines import public_certificates
from iki_server.web.static_headers import add_headers as add_static_headers
from iki_spec.bundles import keys as bundle_keys
from iki_spec.lockfile import repository

env = environ.Env()

# Helm can hold work closed independently of the server's recorded recovery session.
IKI_RECOVERY_MODE_REASON = env("IKI_RECOVERY_MODE_REASON", default="").strip()

BASE_DIR = Path(__file__).resolve().parent

# --- Core -------------------------------------------------------------------

SECRET_KEY: str = env.str("IKI_SECRET_KEY")
DEBUG: bool = env.bool("IKI_DEBUG", default=False)
ALLOWED_HOSTS: list[str] = env.list("IKI_ALLOWED_HOSTS")

#: Name of this deployment (for example ``prod`` or ``dev``). Attached to logs and traces.
IKI_ENVIRONMENT: str = env.str("IKI_ENVIRONMENT")
IKI_RECOVERY_KEY_VERSIONS: dict[str, str] = env.json("IKI_RECOVERY_KEY_VERSIONS", default={})
IKI_BACKUP_HEALTH: dict[str, Any] = env.json("IKI_BACKUP_HEALTH", default={})
IKI_VERSION: str = __version__
try:
    IKI_BUILD_REVISION = Path("/opt/iki/build-revision").read_text(encoding="ascii").strip()
except FileNotFoundError:
    IKI_BUILD_REVISION = ""  # An editable checkout has no image identity.
IKI_DEPLOYMENT_IMAGE: str = env.str("IKI_DEPLOYMENT_IMAGE", default="")
IKI_DATABASE_CUTOVER_REPORT = env.str("IKI_DATABASE_CUTOVER_REPORT", default="")

#: Public base URL of this deployment, e.g. ``https://iki.example.com``. Used
#: in links Iki prints or sends (setup links, emails).
IKI_PUBLIC_URL: str = env.str("IKI_PUBLIC_URL", default="")
# Signed files name this deployment by its whole host and port (core.identity.label), so
# they're no longer than an address can be, and never hold a password.
try:
    _public = urlsplit(IKI_PUBLIC_URL)
    _public_ok = (
        _public.port != 0
        and len(_public.hostname or "") <= 253
        and len(_public.netloc) <= 253 + len(":65535")
        and "@" not in _public.netloc
    )
except ValueError:
    _public_ok = False
if not _public_ok:
    raise environ.ImproperlyConfigured(
        "IKI_PUBLIC_URL's host is at most 253 characters, with an optional port from 1 to "
        "65535 and no user name or password."
    )

INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.postgres",
    "iki_server.core",
    # Before allauth, so Iki's templates override allauth's.
    "iki_server.web",
    "iki_server.accounts",
    "iki_server.org",
    "iki_server.audit",
    "iki_server.setup",
    "iki_server.scim",
    "iki_server.oauth",
    "iki_server.tasks",
    "iki_server.realtime",
    "iki_server.notifications",
    "iki_server.webhooks",
    "iki_server.files",
    "iki_server.entities",
    "iki_server.amounts",
    "iki_server.storage",
    "iki_server.searches",
    "iki_server.runs",
    "iki_server.spreadsheets",
    "iki_server.graph",
    "iki_server.plugins",
    "iki_server.bundles",
    "iki_server.signatures",
    "iki_server.reviews",
    # Sample data to try Iki with (iki-server load_samples); no models of its own.
    "iki_server.samples",
    # The core plugin's types (iki/core.Collection), which every deployment has
    # (ADR 0038). Its app is generated like any plugin's: `make core`.
    "iki_plugin_iki__core.apps.PluginConfig",
    # After every one of Iki's apps: what plugin migrations depend on (ADR 0296).
    "iki_server.anchors",
    "oauth2_provider",
    "allauth",
    "allauth.account",
    "allauth.socialaccount",
    "allauth.socialaccount.providers.openid_connect",
    "allauth.socialaccount.providers.saml",
]

# Plugins (ADR 0006): `iki plugin build` generates a Django app for each, and
# the `iki_installed_plugins` package that lists them in dependency order.
# Without that package (development, tests), no plugins are installed.
#
# The plugins must have been built by this version of Iki, since the models
# and migrations it generates change between versions. Plugins from a local
# directory rather than a pinned commit (`iki deploy build --allow-local`) are
# for development, so the server only accepts them when told to.
IKI_ALLOW_LOCAL_PLUGINS: bool = env.bool("IKI_ALLOW_LOCAL_PLUGINS", default=False)
# Where plugins' export writers run (ADR 0230): the export sandbox's Service,
# tcp://host:port, which the chart sets on web and task pods. `local` runs each writer
# in a child process of the server itself, for development servers and tests only, so it
# needs IKI_ALLOW_LOCAL_PLUGINS. Empty: no sandbox, and a plugin's format can't be exported.
IKI_EXPORT_SANDBOX: str = env.str("IKI_EXPORT_SANDBOX", default="")
if IKI_EXPORT_SANDBOX == "local" and not IKI_ALLOW_LOCAL_PLUGINS:
    raise environ.ImproperlyConfigured(
        "IKI_EXPORT_SANDBOX=local runs plugins' writers in the server's own pod, which is only "
        "for development: set IKI_ALLOW_LOCAL_PLUGINS=true too, or give the sandbox's address."
    )
if IKI_EXPORT_SANDBOX not in ("", "local") and not IKI_EXPORT_SANDBOX.startswith("tcp://"):
    raise environ.ImproperlyConfigured(
        f"IKI_EXPORT_SANDBOX is tcp://host:port, or local; not {IKI_EXPORT_SANDBOX}."
    )
# A deployment's limits on plugins' writers (ADR 0230): any may be lowered, and the fuel
# and the wall clock raised. The sandbox enforces them; the server says which in each
# export's header. The chart sets them from sandbox.limits.
IKI_EXPORT_LIMITS: dict[str, int] = {
    name: env.int(f"IKI_EXPORT_{name.upper()}")
    for name in (
        "fuel_base",
        "fuel_per_byte",
        "max_output",
        "max_request",
        "max_notes",
        "max_note_chars",
    )
    if f"IKI_EXPORT_{name.upper()}" in os.environ
}
try:
    from iki_spec.writers.limits import Limits as _WriterLimits

    _WriterLimits(**IKI_EXPORT_LIMITS)
except ValueError as _error:
    raise environ.ImproperlyConfigured(f"IKI_EXPORT_*: {_error}") from None
# The longest a plugin's writer may take over a file written while its request waits, and
# over one written by a background task, in seconds. Raising the second past 30 minutes
# needs the sandbox's sandbox.limits too, which the chart sets from the same value.
IKI_EXPORT_INLINE_DEADLINE: int = env.int("IKI_EXPORT_INLINE_DEADLINE", default=120)
IKI_EXPORT_BACKGROUND_DEADLINE: int = env.int("IKI_EXPORT_BACKGROUND_DEADLINE", default=30 * 60)
if IKI_EXPORT_INLINE_DEADLINE <= 0 or IKI_EXPORT_BACKGROUND_DEADLINE <= 0:
    raise environ.ImproperlyConfigured("IKI_EXPORT_*_DEADLINE is a number of seconds above 0.")
# The mirrors of Iki's repository this deployment fetches Iki's own plugins from
# (ADR 0114), as its admin set them (the chart's plugins.mirrors). The server
# refuses plugins a build fetched from any other.
IKI_PLUGIN_MIRRORS: list[str] = env.list("IKI_PLUGIN_MIRRORS", default=[])

# Self-hosted workers update themselves (ADR 0060): the server says which
# release to run, and they fetch it from IKI_WORKER_DOWNLOADS, laid out as GitHub's
# releases are (``v<version>/iki-worker-<version>-<target>.tar.gz``, and its
# ``.sigstore.json``), so an internal mirror works too. Each checks the signature
# itself, offline, so the mirror needn't be trusted. Workers more than one minor
# release older than IKI_WORKER_VERSION are refused until they update.
IKI_WORKER_VERSION: str = env.str("IKI_WORKER_VERSION", default=__version__)
IKI_WORKER_UPDATES: bool = env.bool("IKI_WORKER_UPDATES", default=True)
IKI_WORKER_QUARANTINE_DAYS: int = env.int("IKI_WORKER_QUARANTINE_DAYS", default=30)
if IKI_WORKER_QUARANTINE_DAYS < 0:
    raise environ.ImproperlyConfigured("IKI_WORKER_QUARANTINE_DAYS cannot be negative.")
# What one managed backend worker can give a job (ADR 0352), when the pool scales with
# demand: the chart sets it from the workers' limits, so a queued run that no worker of
# that size fits says so, even while the pool has no pods.
IKI_BACKEND_DEMAND_CAPACITY: dict[str, Any] = env.json("IKI_BACKEND_DEMAND_CAPACITY", default={})
IKI_WORKER_REQUIRE_CLIENT_CERT: bool = env.bool("IKI_WORKER_REQUIRE_CLIENT_CERT", default=False)
IKI_WORKER_CERT_PROXY_SECRET: str = env.str("IKI_WORKER_CERT_PROXY_SECRET", default="")

if IKI_WORKER_REQUIRE_CLIENT_CERT and not IKI_WORKER_CERT_PROXY_SECRET:
    raise environ.ImproperlyConfigured(
        "IKI_WORKER_REQUIRE_CLIENT_CERT requires IKI_WORKER_CERT_PROXY_SECRET."
    )

IKI_WORKER_DOWNLOADS: str = env.str(
    "IKI_WORKER_DOWNLOADS", default="https://github.com/yogesh-dhande/iki/releases/download"
).rstrip("/")
# The container tier (ADR 0061): `iki-server provision` starts a pod for runs in
# IKI_RUNS_NAMESPACE, or in the namespace a template names, if it's one of
# IKI_RUNS_NAMESPACES. Each pod runs its environment's image with iki-worker, copied in
# from IKI_RUNS_WORKER_IMAGE, and reaches the server at IKI_RUNS_SERVER_URL.
IKI_RUNS_NAMESPACE: str = env.str("IKI_RUNS_NAMESPACE", default="")
IKI_RUNS_NAMESPACES: list[str] = env.list("IKI_RUNS_NAMESPACES", default=[])
IKI_RUNS_WORKER_IMAGE: str = env.str("IKI_RUNS_WORKER_IMAGE", default="")
IKI_RUNS_SERVER_URL: str = env.str("IKI_RUNS_SERVER_URL", default="")
IKI_RUNS_SERVICE_ACCOUNT: str = env.str("IKI_RUNS_SERVICE_ACCOUNT", default="iki-run")
IKI_RUNS_IMAGE_PULL_SECRETS: list[str] = env.list("IKI_RUNS_IMAGE_PULL_SECRETS", default=[])
#: Plain http:// to the server, for a development cluster without TLS.
IKI_RUNS_ALLOW_HTTP: bool = env.bool("IKI_RUNS_ALLOW_HTTP", default=False)


def _image_policy(raw: str) -> dict[str, Any] | None:
    """Who may have signed the images runs use (ADR 0063), for workers that check them
    themselves: a Slurm cluster's, which no admission controller stands in front of (ADR
    0133). The chart writes it from `containerTier.imagePolicy`."""
    if not raw.strip():
        return None
    try:
        policy = json.loads(raw)
    except ValueError as error:
        raise environ.ImproperlyConfigured(f"IKI_IMAGE_POLICY isn't JSON: {error}") from None
    signer_keys = {"issuer", "subject", "subject_regexp", "repository"}
    ok = (
        isinstance(policy, dict)
        and set(policy) <= {"iki", "approvals"}
        and policy
        and all(
            isinstance(signer, dict)
            and set(signer) <= signer_keys
            and all(isinstance(v, str) for v in signer.values())
            and str(signer.get("issuer", "")).startswith("https://")
            and bool(signer.get("subject") or signer.get("subject_regexp"))
            for signer in policy.values()
        )
    )
    if not ok:
        raise environ.ImproperlyConfigured(
            "IKI_IMAGE_POLICY names who may sign runs' images: "
            '{"iki": {"issuer": "https://…", "subject_regexp": "…"}, "approvals": '
            '{"repository": "ghcr.io/…", "issuer": "https://…", "subject": "…"}}.'
        )
    # Cosign and the Kubernetes policy controller use RE2 and accept one subject
    # selector per identity. Their intersection is the exact subject when it matches.
    for signer in policy.values():
        if (subject := signer.get("subject")) and (pattern := signer.get("subject_regexp")):
            import re2  # type: ignore[import-untyped]

            try:
                matches = re2.search(pattern, subject)
            except re2.error as error:
                raise environ.ImproperlyConfigured(
                    f"Invalid image signer subject regexp: {error}"
                ) from error
            if not matches:
                raise environ.ImproperlyConfigured(
                    "The image signer's subject does not match its subject regexp."
                )
            del signer["subject_regexp"]
    return dict(policy)


IKI_IMAGE_POLICY: dict[str, Any] | None = _image_policy(env.str("IKI_IMAGE_POLICY", default=""))

#: A repository prefix: a registry's host (with a dot, or localhost), its port, and path
#: components as Docker names them.
_IMAGE_PREFIX = (
    r"(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+|localhost)"
    r"(?::[0-9]{1,5})?(?:/[a-z0-9]+(?:(?:[._]|__|-+)[a-z0-9]+)*)*"
)


def _image_registry_aliases(entries: list[str]) -> dict[str, str]:
    """Where the images runs pin by digest are now, as ``source=mirror`` repository
    prefixes (ADR 0375): after a restore, a machine pulls them from the mirror, by the same
    digest (runs/images.py). The chart writes it from ``images.registryAliases``."""
    import re as _re

    found: dict[str, str] = {}
    for entry in entries:
        pair = _re.fullmatch(rf"({_IMAGE_PREFIX})=({_IMAGE_PREFIX})", entry.strip())
        if pair is None or pair.group(1) == pair.group(2):
            raise environ.ImproperlyConfigured(
                f"IKI_IMAGE_REGISTRY_ALIASES: {entry!r} isn't two repository prefixes, such as "
                "us-central1-docker.pkg.dev/lost-project/iki-plugins="
                "us-central1-docker.pkg.dev/new-project/iki-plugins"
            )
        if pair.group(1) in found:
            raise environ.ImproperlyConfigured(
                f"IKI_IMAGE_REGISTRY_ALIASES names {pair.group(1)} twice."
            )
        found[pair.group(1)] = pair.group(2)
    return found


IKI_IMAGE_REGISTRY_ALIASES: dict[str, str] = _image_registry_aliases(
    env.list("IKI_IMAGE_REGISTRY_ALIASES", default=[])
)
# The vm tier (ADR 0074): `iki-server provision` starts cloud machines for runs, tagged
# with IKI_RUNS_VM_OWNER (this deployment's name, which its IAM policy can require), that
# reach the server at IKI_RUNS_VM_SERVER_URL: an address in their VPC, not the cluster's.
IKI_RUNS_VM_OWNER: str = env.str("IKI_RUNS_VM_OWNER", default="")
IKI_RUNS_VM_SERVER_URL: str = env.str("IKI_RUNS_VM_SERVER_URL", default="").rstrip("/")
if IKI_RUNS_VM_OWNER and not re.fullmatch(r"[A-Za-z0-9+=._:/@-]{1,128}", IKI_RUNS_VM_OWNER):
    raise environ.ImproperlyConfigured(
        "IKI_RUNS_VM_OWNER must be a name such as iki-production: letters, digits and +=._:/@-."
    )
if IKI_RUNS_VM_SERVER_URL and not (
    IKI_RUNS_VM_SERVER_URL.startswith("https://")
    or (IKI_RUNS_ALLOW_HTTP and IKI_RUNS_VM_SERVER_URL.startswith("http://"))
):
    raise environ.ImproperlyConfigured(
        "IKI_RUNS_VM_SERVER_URL must be an https:// address: machines send their token to it."
    )
# The CA certificates machines' workers trust besides their own roots, in PEM, when the
# server's certificate is the deployment's own CA's (an internal load balancer's, say).
# Each machine's boot script carries them, so they're a few certificates, not a bundle:
# EC2 allows 16 KiB of user data.
IKI_RUNS_VM_CA_FILE: str = env.str("IKI_RUNS_VM_CA_FILE", default="")
#: The most IKI_RUNS_VM_CA_FILE may hold.
VM_CA_LIMIT = 8 * 1024
#: IKI_RUNS_VM_CA_FILE's certificates, read once and written again as PEM
#: (runs.machines.public_certificates): only these go to machines, never the file itself.
IKI_RUNS_VM_CA_CERTIFICATES = ""
if IKI_RUNS_VM_CA_FILE:
    _vm_ca = Path(IKI_RUNS_VM_CA_FILE)
    if not _vm_ca.is_file():
        raise environ.ImproperlyConfigured(f"IKI_RUNS_VM_CA_FILE: no file at {_vm_ca}")
    if _vm_ca.stat().st_size > VM_CA_LIMIT:
        raise environ.ImproperlyConfigured(
            f"IKI_RUNS_VM_CA_FILE holds more than {VM_CA_LIMIT // 1024} KiB: give the "
            "deployment's own CA certificates, not a bundle of public ones (machines trust "
            "those already)."
        )
    try:
        IKI_RUNS_VM_CA_CERTIFICATES = public_certificates(_vm_ca.read_bytes())
    except ValueError as _vm_ca_error:
        raise environ.ImproperlyConfigured(
            f"IKI_RUNS_VM_CA_FILE: {_vm_ca} {_vm_ca_error}."
        ) from None
# Where the vm tier's machines start: EC2 (`aws`, ADR 0074), or Compute Engine (`gcp`,
# ADR 0107), in IKI_RUNS_VM_GCP_PROJECT, from IKI_RUNS_VM_GCP_INSTANCE_TEMPLATE (the
# vm-tier module's, unless a compute template names its own), with disks encrypted by
# IKI_RUNS_VM_GCP_KMS_KEY (unless a template names its own). On Compute Engine,
# IKI_RUNS_VM_OWNER starts every machine's, disk's and image's name, as the provisioner's
# IAM condition requires, and labels them, so it's a short lowercase name.
IKI_RUNS_VM_CLOUD: str = env.str("IKI_RUNS_VM_CLOUD", default="aws")
IKI_RUNS_VM_GCP_PROJECT: str = env.str("IKI_RUNS_VM_GCP_PROJECT", default="")
IKI_RUNS_VM_GCP_INSTANCE_TEMPLATE: str = env.str(
    "IKI_RUNS_VM_GCP_INSTANCE_TEMPLATE", default=""
).removeprefix("https://www.googleapis.com/compute/v1/")
IKI_RUNS_VM_GCP_KMS_KEY: str = env.str("IKI_RUNS_VM_GCP_KMS_KEY", default="")
if IKI_RUNS_VM_CLOUD not in ("aws", "gcp"):
    raise environ.ImproperlyConfigured("IKI_RUNS_VM_CLOUD must be aws or gcp.")
if IKI_RUNS_VM_CLOUD == "gcp" and IKI_RUNS_VM_OWNER:
    if not re.fullmatch(r"[a-z][a-z0-9-]{1,18}[a-z0-9]", IKI_RUNS_VM_OWNER):
        raise environ.ImproperlyConfigured(
            "IKI_RUNS_VM_OWNER on Compute Engine must be 3 to 20 lowercase letters, digits "
            "and hyphens, starting with a letter, such as iki-production: it starts machines' "
            "names."
        )
    if not re.fullmatch(r"[a-z][-a-z0-9.:]{4,61}[a-z0-9]", IKI_RUNS_VM_GCP_PROJECT):
        raise environ.ImproperlyConfigured(
            "Set IKI_RUNS_VM_GCP_PROJECT to the project the vm tier's machines start in."
        )
    if IKI_RUNS_VM_GCP_INSTANCE_TEMPLATE and not re.fullmatch(
        r"projects/[^/]+/(global|regions/[a-z0-9-]+)/instanceTemplates/[a-z][-a-z0-9]*",
        IKI_RUNS_VM_GCP_INSTANCE_TEMPLATE,
    ):
        raise environ.ImproperlyConfigured(
            "IKI_RUNS_VM_GCP_INSTANCE_TEMPLATE must be an instance template, such as "
            "projects/<project>/regions/<region>/instanceTemplates/<name>."
        )
    if IKI_RUNS_VM_GCP_KMS_KEY and not re.fullmatch(
        r"projects/[^/]+/locations/[^/]+/keyRings/[^/]+/cryptoKeys/[^/]+",
        IKI_RUNS_VM_GCP_KMS_KEY,
    ):
        raise environ.ImproperlyConfigured(
            "IKI_RUNS_VM_GCP_KMS_KEY must be a Cloud KMS key, such as "
            "projects/<project>/locations/<region>/keyRings/<ring>/cryptoKeys/<key>."
        )


def _named_mirror(url: str, named: list[str]) -> bool:
    """Whether ``url`` is one of ``named``, however each is written."""
    remote = repository(url)
    return remote is not None and any(remote == repository(m) for m in named)


if find_spec("iki_installed_plugins") is not None:
    import iki_installed_plugins as _plugins  # type: ignore[import-not-found]

    _built_by = getattr(_plugins, "IKI_VERSION", "an older version")
    if _built_by != __version__:
        raise environ.ImproperlyConfigured(
            f"The plugins were built by Iki {_built_by}, but this is Iki {__version__}. "
            f"Build them with `iki deploy build` from Iki {__version__}."
        )
    if getattr(_plugins, "LOCAL", False) and not IKI_ALLOW_LOCAL_PLUGINS:
        raise environ.ImproperlyConfigured(
            "The plugins include one from a local directory, which is only for development. "
            "Pin it to a git commit, or set IKI_ALLOW_LOCAL_PLUGINS=true on a development server."
        )
    _unnamed = [
        m for m in getattr(_plugins, "MIRRORS", ()) if not _named_mirror(m, IKI_PLUGIN_MIRRORS)
    ]
    if _unnamed:
        raise environ.ImproperlyConfigured(
            f"The plugins were fetched from {', '.join(_unnamed)}, which this deployment doesn't "
            "name as a mirror of Iki's repository. Its admin names them in the chart's "
            "plugins.mirrors (IKI_PLUGIN_MIRRORS); or build the plugins from the mirrors it "
            "does name."
        )
    INSTALLED_APPS += _plugins.APPS

MIDDLEWARE = [
    # Health checks answer before host validation and HTTPS redirects, so
    # kubelet probes (which use the pod IP and plain HTTP) always reach them.
    "iki_server.health.HealthCheckMiddleware",
    "iki_server.observability.middleware.RequestLogMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "iki_server.web.middleware.SecurityHeadersMiddleware",
    "iki_server.web.csp.ContentSecurityPolicyMiddleware",
    "iki_server.api.middleware.ApiResponseMiddleware",
    "iki_server.web.standby_conflict.middleware",
    # servestatic, also caching the web app's Vite-hashed files for ever.
    "iki_server.web.frontend.ServeStaticMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "iki_server.audit.log.AuditContextMiddleware",
    "allauth.account.middleware.AccountMiddleware",
    "iki_server.accounts.session_policy.SessionPolicyMiddleware",
    "iki_server.web.read_only.read_only_middleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "iki_server.urls"
ASGI_APPLICATION = "iki_server.asgi.application"
WSGI_APPLICATION = None

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.template.context_processors.csp",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "iki_server.web.context_processors.installation",
                "iki_server.web.context_processors.search_palette",
                "iki_server.org.context_processors.navigation",
            ],
        },
    }
]

# Confirmation messages ("Added Ada to Structural Biology") live in the
# server-side session, not in a cookie.
MESSAGE_STORAGE = "django.contrib.messages.storage.session.SessionStorage"

# --- Database ---------------------------------------------------------------
# Postgres is the only supported database. Connections come from psycopg's
# pool, which is what Django recommends under ASGI. CONN_MAX_AGE must stay 0
# when the pool is on.

DATABASES = {
    "default": {
        **env.db_url("IKI_DATABASE_URL"),
        "CONN_MAX_AGE": 0,
        "CONN_HEALTH_CHECKS": True,
        "IKI_SSLROOTCERT_SHA256": env.str("IKI_DB_SSLROOTCERT_SHA256", default=""),
        "OPTIONS": {
            # The test suite turns the pool off: pooled connections held by
            # other threads would block dropping the test database.
            "pool": (
                {
                    "min_size": env.int("IKI_DB_POOL_MIN_SIZE", default=2),
                    "max_size": env.int("IKI_DB_POOL_MAX_SIZE", default=10),
                    "timeout": env.float("IKI_DB_POOL_TIMEOUT_SECONDS", default=10.0),
                }
                if env.bool("IKI_DB_POOL", default=True)
                else False
            ),
            "connect_timeout": env.int("IKI_DB_CONNECT_TIMEOUT_SECONDS", default=5),
            "application_name": "iki-server",
            # Every value travels as a bind parameter, apart from the statement's text:
            # the text PostgreSQL holds while a statement runs, which Query Insights
            # and Performance Insights sample, carries $1, $2 and never a record value
            # (ADR 0395). Django leaves psycopg's prepared statements off, so each
            # statement is still planned for its own values.
            "server_side_binding": True,
            # No JIT compiling of plans. A permission filter's subqueries make Postgres
            # estimate a request's few-row query in the millions, past where it compiles
            # the plan, and compiling took seconds where running it takes milliseconds:
            # 3 s for the unread count in every page's /api/v1/me on a large project.
            "options": "-c jit=off",
            # verify-full checks the server certificate and hostname.
            "sslmode": env.str("IKI_DB_SSLMODE", default="verify-full"),
            **(
                {"channel_binding": env.str("IKI_DB_CHANNEL_BINDING")}
                if env.str("IKI_DB_CHANNEL_BINDING", default="")
                else {}
            ),
            **(
                {"sslrootcert": env.str("IKI_DB_SSLROOTCERT")}
                if env.str("IKI_DB_SSLROOTCERT", default="")
                else {}
            ),
        },
    }
}
if DATABASES["default"]["ENGINE"] != "django.db.backends.postgresql":
    raise environ.ImproperlyConfigured("IKI_DATABASE_URL must point at PostgreSQL")
# Django's backend, giving pooled connections back however a thread ends.
DATABASES["default"]["ENGINE"] = "iki_server.core.postgresql"
if env.str("IKI_RECOVERY_DATABASE_URL", default=""):
    DATABASES["recovery"] = {
        **DATABASES["default"],
        **env.db_url("IKI_RECOVERY_DATABASE_URL"),
        "ENGINE": "iki_server.core.postgresql",
        "IKI_SSLROOTCERT_SHA256": env.str(
            "IKI_RECOVERY_DB_SSLROOTCERT_SHA256",
            default=DATABASES["default"]["IKI_SSLROOTCERT_SHA256"],
        ),
        "OPTIONS": {
            **DATABASES["default"]["OPTIONS"],
            "pool": False,
            **(
                {"sslrootcert": env.str("IKI_RECOVERY_DB_SSLROOTCERT")}
                if env.str("IKI_RECOVERY_DB_SSLROOTCERT", default="")
                else {}
            ),
        },
    }

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# --- HTTP security ----------------------------------------------------------
# IKI_HTTPS=true (the default) means clients reach Iki over HTTPS, usually
# through a TLS-terminating load balancer. Only local development turns it off,
# and a personal installation that browsers reach at http://localhost on the same
# machine, where nothing crosses a network (ADR 0360; install.py --loopback).

#: Refuse to turn ready when connected as a role that can change the schema
#: or the audit log (ADR 0025). Only the test suite, which owns its throwaway
#: database, turns this off.
IKI_DB_REQUIRE_LEAST_PRIVILEGE: bool = env.bool("IKI_DB_REQUIRE_LEAST_PRIVILEGE", default=True)

HTTPS: bool = env.bool("IKI_HTTPS", default=True)
if not HTTPS:
    # oauthlib refuses plain http unless told otherwise; only local
    # development runs without HTTPS, and there everything is plain http.
    os.environ.setdefault("OAUTHLIB_INSECURE_TRANSPORT", "1")
SECURE_SSL_REDIRECT = HTTPS
SECURE_HSTS_SECONDS = 63_072_000 if HTTPS else 0  # two years
SECURE_HSTS_INCLUDE_SUBDOMAINS = HTTPS
SECURE_HSTS_PRELOAD = HTTPS
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"
SECURE_CROSS_ORIGIN_OPENER_POLICY = "same-origin"
X_FRAME_OPTIONS = "DENY"
CSRF_TRUSTED_ORIGINS: list[str] = env.list("IKI_CSRF_TRUSTED_ORIGINS", default=[])
CSRF_FAILURE_VIEW = "iki_server.web.errors.csrf_failure"

# Content Security Policy (Django's built-in middleware, extended in
# iki_server.web.csp for the identity provider's form-action origin).
# Nothing inline, nothing from other origins.
SECURE_CSP = {
    "default-src": [CSP.NONE],
    "script-src": [CSP.SELF],
    "style-src": [CSP.SELF],
    "img-src": [CSP.SELF, "data:", "blob:"],
    "font-src": [CSP.SELF],
    "connect-src": [CSP.SELF],
    "manifest-src": [CSP.SELF],
    "form-action": [CSP.SELF],
    # Plugins' components, in sandboxed frames of their own (ADR 0084).
    "frame-src": [CSP.SELF],
    # The web app's Web Workers, such as iki-wasm's parsers (ADR 0088).
    "worker-src": [CSP.SELF],
    "frame-ancestors": [CSP.NONE],
    "base-uri": [CSP.NONE],
    "object-src": [CSP.NONE],
    "require-trusted-types-for": ["'script'"],
    # The one policy the app makes: it creates its workers, from its own scripts only.
    "trusted-types": ["iki-workers"],
    "upgrade-insecure-requests": HTTPS,
    "report-uri": ["/csp-report/"],
    "report-to": ["csp"],
}

# --- Encryption of stored secrets ------------------------------------------
# Comma-separated Fernet keys; the first encrypts, all decrypt. Generate one
# with: openssl rand -base64 32 | tr '+/' '-_'

IKI_ENCRYPTION_KEYS: list[str] = env.list("IKI_ENCRYPTION_KEYS")
try:
    validate_encryption_keys(IKI_ENCRYPTION_KEYS)
except ValueError as error:
    raise environ.ImproperlyConfigured(f"IKI_ENCRYPTION_KEYS: {error}") from None

# --- Bundles between deployments (ADR 0096) ---------------------------------
# This deployment's Ed25519 key, which signs the bundles it exports: its 32-byte
# seed in base64url. Make one with `iki-server bundle_key`. Without it, nothing
# can be exported.
IKI_BUNDLE_SIGNING_KEY: str = env.str("IKI_BUNDLE_SIGNING_KEY", default="")
# The deployments whose bundles it imports, with their public keys, as
# comma-separated name=ed25519:... pairs (`iki-server bundle_key --public` there).
IKI_BUNDLE_TRUSTED_KEYS: dict[str, tuple[str, ...]] = {}
# The most a bundle's members may come to uncompressed, against archives that
# unpack to far more than they are.
IKI_BUNDLE_MAX_BYTES: int = env.int("IKI_BUNDLE_MAX_BYTES", default=100 * 1024**3)

try:
    if IKI_BUNDLE_SIGNING_KEY:
        bundle_keys.private_key(IKI_BUNDLE_SIGNING_KEY)
    IKI_BUNDLE_TRUSTED_KEYS = bundle_keys.trusted(env.str("IKI_BUNDLE_TRUSTED_KEYS", default=""))
except ValueError as error:
    raise environ.ImproperlyConfigured(f"Bundle keys: {error}.") from None

# --- Sign-in and sessions ---------------------------------------------------
# Organization single sign-on or the personal passkey (ADRs 0023 and 0358).

AUTH_USER_MODEL = "iki_accounts.User"
AUTHENTICATION_BACKENDS = ["allauth.account.auth_backends.AuthenticationBackend"]
LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "home"
LOGOUT_REDIRECT_URL = "signed_out"
PASSWORD_HASHERS = ["django.contrib.auth.hashers.ScryptPasswordHasher"]

#: API requests per account's browser sessions or bearer tokens, separately (ADR 0027).
IKI_API_RATE_LIMIT_PER_MINUTE: int = env.int("IKI_API_RATE_LIMIT_PER_MINUTE", default=1200)
IKI_API_TOKEN_RATE_LIMIT_PER_MINUTE: int = env.int(
    "IKI_API_TOKEN_RATE_LIMIT_PER_MINUTE", default=600
)

# --- OAuth 2.1 server (ADR 0028) ------------------------------------------------

OAUTH2_PROVIDER_APPLICATION_MODEL = "iki_oauth.Client"
#: Fetch Client ID Metadata Documents from clients' https URLs. Needs egress
#: to the internet, so the Helm chart turns it on only when asked.
IKI_OAUTH_CLIENT_METADATA_DOCUMENTS: bool = env.bool(
    "IKI_OAUTH_CLIENT_METADATA_DOCUMENTS", default=False
)
#: DOT's deploy check refuses any "http" in ALLOWED_REDIRECT_URI_SCHEMES, which
#: would also refuse native apps' loopback callbacks (RFC 8252 §7.3).
#: iki_server.oauth.redirects allows http only to loopback hosts, at
#: registration and at every authorization request, which is what §2.1 asks.
SILENCED_SYSTEM_CHECKS = ["oauth2_provider.E003"]
OAUTH2_PROVIDER: dict[str, object] = {
    "SCOPES_BACKEND_CLASS": "iki_server.oauth.scopes.IkiScopes",
    "OAUTH2_VALIDATOR_CLASS": "iki_server.oauth.validators.IkiValidator",
    # oauthlib's grants, and token exchange for delegations (ADR 0073).
    "OAUTH2_SERVER_CLASS": "iki_server.oauth.exchange.Server",
    "SCOPES": {},  # IkiScopes supplies them
    "DEFAULT_SCOPES": [],
    # Short-lived access tokens; refresh tokens rotate, and reusing an old one
    # revokes the whole family (RFC 9700 §4.14).
    "ACCESS_TOKEN_EXPIRE_SECONDS": env.int("IKI_OAUTH_ACCESS_TOKEN_MINUTES", default=60) * 60,
    "REFRESH_TOKEN_EXPIRE_SECONDS": env.int("IKI_OAUTH_REFRESH_TOKEN_DAYS", default=30) * 86400,
    "ROTATE_REFRESH_TOKEN": True,
    "REFRESH_TOKEN_REUSE_PROTECTION": True,
    "AUTHORIZATION_CODE_EXPIRE_SECONDS": 60,
    "PKCE_REQUIRED": True,
    "REQUEST_APPROVAL_PROMPT": "force",
    # Native apps redirect to http://127.0.0.1:<any port> (RFC 8252 §7.3).
    "ALLOW_LOCALHOST_LOOPBACK": True,
    "ALLOWED_REDIRECT_URI_SCHEMES": ["https", "http"],
    "ALLOW_URI_WILDCARDS": False,
    "CLIENT_SECRET_GENERATOR_LENGTH": 64,
    "DEVICE_FLOW_INTERVAL": 5,
    # IkiValidator.validate_device_code sets the user and scopes, after its checks.
    "OAUTH_PRE_TOKEN_VALIDATION": [],
    # RFC 8628 wants an absolute URL; IKI_PUBLIC_URL is required in production.
    "OAUTH_DEVICE_VERIFICATION_URI": f"{IKI_PUBLIC_URL.rstrip('/')}/oauth/device/",
    # Every RFC 9700 recommendation, enforced.
    "COMPLIANT_BCP_RFC9700_IMPLICIT_GRANT": True,
    "COMPLIANT_BCP_RFC9700_PASSWORD_GRANT": True,
    "COMPLIANT_BCP_RFC9700_PKCE_METHOD": True,
    "COMPLIANT_BCP_RFC9700_ACCESS_TOKEN_TRANSPORT": True,
    "COMPLIANT_BCP_RFC9700_AUTHZ_RESPONSE_ISS": True,
    "COMPLIANT_BCP_RFC9700_TOKEN_STORAGE": True,
    "COMPLIANT_BCP_RFC9700_REFRESH_TOKEN": True,
    "COMPLIANT_BCP_RFC9700_REDIRECT_URI_SCHEME": True,
    "COMPLIANT_BCP_RFC9700_REDIRECT_URI_MATCHING": True,
    "COMPLIANT_BCP_RFC9700_PKCE_REQUIRED": True,
    # Self-registration: anyone may register; an Org Admin approves (iki_server.oauth).
    "DCR_ENABLED": True,
    "DCR_REGISTRATION_PERMISSION_CLASSES": ("oauth2_provider.dcr.AllowAllDCRPermission",),
    "CIMD_ENABLED": IKI_OAUTH_CLIENT_METADATA_DOCUMENTS,
    "OAUTH2_RESPONSE_TYPES_SUPPORTED": ["code"],
    "OAUTH2_GRANT_TYPES_SUPPORTED": [
        "authorization_code",
        "refresh_token",
        "client_credentials",
        "urn:ietf:params:oauth:grant-type:device_code",
        "urn:ietf:params:oauth:grant-type:token-exchange",
    ],
    "OAUTH2_TOKEN_ENDPOINT_AUTH_METHODS_SUPPORTED": ["none", "client_secret_basic"],
    "OAUTH2_PROTECTED_RESOURCE_BEARER_METHODS_SUPPORTED": ["header"],
    "OAUTH2_PROTECTED_RESOURCE_NAME": "Iki",
    # Tokens for the MCP server (RFC 8707) also serve the API calls its tools make.
    "RESOURCE_SERVER_TOKEN_RESOURCE_VALIDATOR": "iki_server.mcp.api.resource_allowed",
}

SESSION_ENGINE = "iki_server.accounts.sessions"
#: Idle timeout. The absolute limit is IKI_SESSION_MAX_AGE_SECONDS.
SESSION_COOKIE_AGE = env.int("IKI_SESSION_IDLE_TIMEOUT_MINUTES", default=8 * 60) * 60
IKI_SESSION_MAX_AGE_SECONDS: int = env.int("IKI_SESSION_MAX_AGE_HOURS", default=24) * 3600
SESSION_SAVE_EVERY_REQUEST = False
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"  # sent on the identity provider's redirect back to Iki
SESSION_COOKIE_SECURE = HTTPS
CSRF_COOKIE_HTTPONLY = True
CSRF_COOKIE_SAMESITE = "Strict"
CSRF_COOKIE_SECURE = HTTPS
# The __Host- prefix makes browsers refuse these cookies unless they are
# Secure, host-only and path=/, so no subdomain can set or overwrite them.
SESSION_COOKIE_NAME = "__Host-iki_session" if HTTPS else "iki_session"
CSRF_COOKIE_NAME = "__Host-iki_csrf" if HTTPS else "iki_csrf"

ACCOUNT_ADAPTER = "iki_server.accounts.adapters.AccountAdapter"
ACCOUNT_USER_MODEL_USERNAME_FIELD = None
ACCOUNT_LOGIN_METHODS = {"email"}
ACCOUNT_SIGNUP_FIELDS = ["email*"]
ACCOUNT_EMAIL_VERIFICATION = "none"
ACCOUNT_SESSION_REMEMBER = False
SOCIALACCOUNT_ONLY = True
IKI_IDENTITY_PROVIDER_CA_FILE: str = env.str("IKI_IDENTITY_PROVIDER_CA_FILE", default="")
if IKI_IDENTITY_PROVIDER_CA_FILE and not Path(IKI_IDENTITY_PROVIDER_CA_FILE).is_file():
    raise environ.ImproperlyConfigured("IKI_IDENTITY_PROVIDER_CA_FILE must name a CA bundle.")
SOCIALACCOUNT_ADAPTER = "iki_server.accounts.adapters.SocialAccountAdapter"
SOCIALACCOUNT_AUTO_SIGNUP = True
SOCIALACCOUNT_LOGIN_ON_GET = False  # starting a sign-in takes a POST with a CSRF token
SOCIALACCOUNT_EMAIL_AUTHENTICATION = False  # never link accounts by email
SOCIALACCOUNT_EMAIL_AUTHENTICATION_AUTO_CONNECT = False
SOCIALACCOUNT_PROVIDERS = {
    "saml": {"provider_class": "iki_server.accounts.saml.SamlProvider"},
    "openid_connect": {"provider_class": "iki_server.accounts.oidc.IkiOIDCProvider"},
}
SOCIALACCOUNT_STORE_TOKENS = False
SOCIALACCOUNT_REQUESTS_TIMEOUT = 10
SOCIALACCOUNT_OPENID_CONNECT_URL_PREFIX = "oidc"

# --- Email ------------------------------------------------------------------
# IKI_EMAIL_URL turns email notifications on:
#   smtp+tls://user:password@email-smtp.eu-west-1.amazonaws.com:587  (STARTTLS)
#   smtp+ssl://user:password@smtp.example.com:465                    (TLS from the start)
# Plain smtp:// sends credentials and mail unencrypted, so it's refused
# unless IKI_HTTPS is off (local development) or IKI_EMAIL_ALLOW_PLAINTEXT
# says the relay is inside your own network. Percent-encode special
# characters in the user and password.
# A relay that takes mail from allowed addresses has no user and password.
# IKI_EMAIL_CA_FILE names the CA that signs a relay's certificate, if an
# internal CA does: Iki then trusts it instead of the public CAs.

_EMAIL_URL = env.str("IKI_EMAIL_URL", default="")
IKI_EMAIL_CA_FILE: str = env.str("IKI_EMAIL_CA_FILE", default="")
if IKI_EMAIL_CA_FILE and not Path(IKI_EMAIL_CA_FILE).is_file():
    raise environ.ImproperlyConfigured(f"IKI_EMAIL_CA_FILE: no file at {IKI_EMAIL_CA_FILE}")
IKI_EMAIL_ENABLED: bool = bool(_EMAIL_URL)
if IKI_EMAIL_ENABLED:
    _scheme = _EMAIL_URL.split("://", 1)[0]
    if _scheme not in ("smtp", "smtp+tls", "smtp+ssl"):
        raise environ.ImproperlyConfigured(
            "IKI_EMAIL_URL must start with smtp+tls:// (STARTTLS), smtp+ssl:// (TLS from the "
            "start) or smtp:// (no encryption)."
        )
    if _scheme == "smtp" and HTTPS and not env.bool("IKI_EMAIL_ALLOW_PLAINTEXT", default=False):
        raise environ.ImproperlyConfigured(
            "IKI_EMAIL_URL sends mail without encryption. Use smtp+tls:// or smtp+ssl://, or "
            "set IKI_EMAIL_ALLOW_PLAINTEXT=true for a relay inside your own network."
        )
    _email = env.email_url_config(_EMAIL_URL)
    MAILERS: dict[str, dict[str, Any]] = {
        "default": {
            "BACKEND": "iki_server.notifications.mail.EmailBackend",
            "OPTIONS": {
                "host": _email["EMAIL_HOST"] or "",
                "port": _email["EMAIL_PORT"] or {"smtp+ssl": 465, "smtp+tls": 587}.get(_scheme, 25),
                "username": _email["EMAIL_HOST_USER"] or "",
                "password": _email["EMAIL_HOST_PASSWORD"] or "",
                "use_tls": _scheme == "smtp+tls",
                "use_ssl": _scheme == "smtp+ssl",
                "timeout": 20,
            },
        }
    }
    #: The sender, such as ``Iki <iki@example.com>``. Use an address your mail
    #: system lets Iki send as (SPF, DKIM), or mail lands in spam.
    DEFAULT_FROM_EMAIL: str = env.str("IKI_EMAIL_FROM")
else:
    # Iki sends nothing: notifications stay in Iki. Django's deployment check
    # flags the dummy backend (mail.E001); here it's the operator's choice.
    MAILERS = {"default": {"BACKEND": "django.core.mail.backends.dummy.EmailBackend"}}
    SILENCED_SYSTEM_CHECKS.append("mail.E001")

#: How long an email about records waits for others of its kind to join it, so a change to
#: many records, or many changes at once, sends one email rather than one each (ADR 0129).
IKI_NOTIFICATION_BATCH_SECONDS: int = env.int("IKI_NOTIFICATION_BATCH_SECONDS", default=120)

# --- Webhooks -------------------------------------------------------------------
# Webhooks go to public HTTPS addresses only (see webhooks/sender.py). For
# receivers inside your network, list their networks (CIDRs, comma-separated)
# and, if their certificates come from an internal CA, give its bundle.

try:
    IKI_WEBHOOK_ALLOWED_NETWORKS: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = [
        ipaddress.ip_network(network.strip())
        for network in env.list("IKI_WEBHOOK_ALLOWED_NETWORKS", default=[])
        if network.strip()
    ]
except ValueError as _error:
    raise environ.ImproperlyConfigured(
        f"IKI_WEBHOOK_ALLOWED_NETWORKS must be CIDRs such as 10.20.0.0/16: {_error}"
    ) from None
#: Plain http:// receivers: for development, never production.
IKI_WEBHOOK_ALLOW_HTTP: bool = env.bool("IKI_WEBHOOK_ALLOW_HTTP", default=False)
if IKI_WEBHOOK_ALLOW_HTTP and HTTPS:
    raise environ.ImproperlyConfigured(
        "IKI_WEBHOOK_ALLOW_HTTP sends webhooks unencrypted; it's only for development "
        "(IKI_HTTPS=false). Give internal receivers HTTPS, with IKI_WEBHOOK_CA_FILE for "
        "an internal CA."
    )
IKI_WEBHOOK_CA_FILE: str = env.str("IKI_WEBHOOK_CA_FILE", default="")
if IKI_WEBHOOK_CA_FILE and not Path(IKI_WEBHOOK_CA_FILE).is_file():
    raise environ.ImproperlyConfigured(f"IKI_WEBHOOK_CA_FILE: no file at {IKI_WEBHOOK_CA_FILE}")

# --- Egress (ADR 0053) ------------------------------------------------------
# Runs reach the internet only through Iki's egress proxy (`iki-server
# egress_proxy`), and only the hosts their action declares. Without a proxy,
# actions that declare hosts can't run here.


def _proxy_url(name: str, *, credentials: bool) -> str:
    value: str = env.str(name, default="")
    if not value:
        return ""
    parts = urlsplit(value)
    try:
        port = parts.port
    except ValueError:
        port = None
    if (
        parts.scheme != "http"
        or not parts.hostname
        or port is None
        or parts.path not in ("", "/")
        or parts.query
        or parts.fragment
        or (parts.username is not None and not credentials)
    ):
        example = (
            "http://user:password@proxy.example.com:3128"
            if credentials
            else "http://iki-egress-proxy:3128"
        )
        raise environ.ImproperlyConfigured(f"{name} must be an address such as {example}.")
    return value.rstrip("/")


#: Where workers reach the egress proxy, such as http://iki-egress-proxy:3128.
IKI_EGRESS_PROXY_URL: str = _proxy_url("IKI_EGRESS_PROXY_URL", credentials=False)
#: Where vm-tier machines reach it: through an internal load balancer in their VPC, say.
#: Without it, their runs reach no hosts.
IKI_RUNS_VM_EGRESS_PROXY_URL: str = _proxy_url("IKI_RUNS_VM_EGRESS_PROXY_URL", credentials=False)
#: The proxy's own way out, for networks where everything goes through a corporate proxy.
#: The proxy still checks each host against what the action declares.
IKI_EGRESS_UPSTREAM_PROXY: str = _proxy_url("IKI_EGRESS_UPSTREAM_PROXY", credentials=True)
try:
    #: Networks (CIDRs) inside the firewall that actions may reach, such as a LIMS's.
    IKI_EGRESS_ALLOWED_NETWORKS: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = [
        ipaddress.ip_network(network.strip())
        for network in env.list("IKI_EGRESS_ALLOWED_NETWORKS", default=[])
        if network.strip()
    ]
except ValueError as _error:
    raise environ.ImproperlyConfigured(
        f"IKI_EGRESS_ALLOWED_NETWORKS must be CIDRs such as 10.20.0.0/16: {_error}"
    ) from None

#: The egress proxy's private key for outside APIs (ADR 0130): a PEM file the proxy reads
#: at start. Each attempt's certificates for its APIs' hosts are signed for its public key.
#: Every replica mounts the same one, so a restarted replica serves attempts leased before.
#: Without it, the proxy only tunnels, and actions that call outside APIs can't run.
IKI_EGRESS_GATEWAY_KEY_FILE: str = env.str("IKI_EGRESS_GATEWAY_KEY_FILE", default="")

# --- Run secrets (ADR 0054) ------------------------------------------------
# The secrets actions declare, kept in the deployment's secret manager and
# mounted here (a Kubernetes Secret, synced by External Secrets or the like):
# one file per secret, named for its plugin's label and name, such as
# iki__dna.NCBI_API_KEY. Web pods and the egress proxy mount it (the proxy adds
# outside APIs' keys to their calls, ADR 0130); each run gets only its own.

IKI_RUN_SECRETS_DIR: str = env.str("IKI_RUN_SECRETS_DIR", default="")
if IKI_RUN_SECRETS_DIR and not Path(IKI_RUN_SECRETS_DIR).is_dir():
    raise environ.ImproperlyConfigured(
        f"IKI_RUN_SECRETS_DIR: no directory at {IKI_RUN_SECRETS_DIR}"
    )

# --- Files ------------------------------------------------------------------
# Object storage for entities' files (ADR 0036): S3, or an S3-compatible store
# such as SeaweedFS in development, or Google Cloud Storage through its own API
# (ADR 0109). S3's credentials come from the standard AWS chain
# (AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY, or the pod's IAM role); Cloud
# Storage's from Google's (Workload Identity on GKE), with no key.
# Without a bucket, the files API answers 503.

#: ``s3`` (S3 and S3-compatible stores) or ``gcs`` (Cloud Storage's own API).
IKI_FILES_BACKEND: str = env.str("IKI_FILES_BACKEND", default="s3")
if IKI_FILES_BACKEND not in ("s3", "gcs"):
    raise environ.ImproperlyConfigured(
        f"IKI_FILES_BACKEND must be s3 or gcs, not {IKI_FILES_BACKEND!r}"
    )
#: The scheme of the URIs Iki records for files: s3://bucket/key or gs://bucket/key.
_FILES_SCHEME = "gs" if IKI_FILES_BACKEND == "gcs" else "s3"
IKI_FILES_BUCKET: str = env.str("IKI_FILES_BUCKET", default="")
#: Every key Iki writes starts with this, so one bucket can serve several deployments.
IKI_FILES_PREFIX: str = env.str("IKI_FILES_PREFIX", default="").strip("/")
IKI_FILES_REGION: str = env.str("IKI_FILES_REGION", default="us-east-1")
#: For S3-compatible stores, or a Cloud Storage emulator; empty for AWS S3 or Cloud Storage.
IKI_FILES_ENDPOINT_URL: str = env.str("IKI_FILES_ENDPOINT_URL", default="")
#: Where browsers and workers reach the store, if not the same address (signed URLs name it).
IKI_FILES_PUBLIC_ENDPOINT_URL: str = env.str(
    "IKI_FILES_PUBLIC_ENDPOINT_URL", default=IKI_FILES_ENDPOINT_URL
)
#: Where workers reach the store, if not where browsers do (signed URLs for them name it).
#: Empty: the same address as browsers.
IKI_FILES_WORKER_ENDPOINT_URL: str = env.str("IKI_FILES_WORKER_ENDPOINT_URL", default="")
#: A CA bundle (PEM) for a store whose HTTPS certificate comes from an internal CA. The
#: server's own requests to the store trust it instead of the public CAs. Empty: public CAs.
IKI_FILES_CA_BUNDLE: str = env.str("IKI_FILES_CA_BUNDLE", default="")
try:
    from iki_spec.model import parse_size as _parse_size

    IKI_FILES_MAX_UPLOAD_BYTES: int = _parse_size(
        env.str("IKI_FILES_MAX_UPLOAD_SIZE", default="100GiB")
    )
except ValueError as _error:
    raise environ.ImproperlyConfigured(
        f"IKI_FILES_MAX_UPLOAD_SIZE must be a size such as 100GiB: {_error}"
    ) from None

# Only deployment configuration supplies the scan adapter's import path (ADR 0216).
IKI_FILES_SCANNER: str = env.str("IKI_FILES_SCANNER", default="iki_server.files.scanner.clamd")
if len(IKI_FILES_SCANNER) > 255 or not re.fullmatch(
    r"(?:[A-Za-z_]\w*\.)+[A-Za-z_]\w*", IKI_FILES_SCANNER
):
    raise environ.ImproperlyConfigured("IKI_FILES_SCANNER must be a dotted path to a scan adapter.")
IKI_CLAMD_HOST: str = env.str("IKI_CLAMD_HOST", default="localhost")
IKI_CLAMD_PORT: int = env.int("IKI_CLAMD_PORT", default=3310)
IKI_CLAMD_TIMEOUT_SECONDS: int = env.int("IKI_CLAMD_TIMEOUT_SECONDS", default=120)
if not IKI_CLAMD_HOST or not 1 <= IKI_CLAMD_PORT <= 65535:
    raise environ.ImproperlyConfigured(
        "IKI_CLAMD_HOST and IKI_CLAMD_PORT must name a TCP endpoint."
    )
if IKI_CLAMD_TIMEOUT_SECONDS < 1:
    raise environ.ImproperlyConfigured("IKI_CLAMD_TIMEOUT_SECONDS must be positive.")
try:
    IKI_FILES_SCAN_MAX_BYTES: int = _parse_size(
        env.str("IKI_FILES_SCAN_MAX_SIZE", default="100MiB")
    )
except ValueError as _error:
    raise environ.ImproperlyConfigured(
        f"IKI_FILES_SCAN_MAX_SIZE must be a size such as 100MiB: {_error}"
    ) from None
if IKI_FILES_SCAN_MAX_BYTES >= 2**63:
    raise environ.ImproperlyConfigured("IKI_FILES_SCAN_MAX_SIZE is too large.")
if IKI_FILES_SCANNER == "iki_server.files.scanner.clamd" and IKI_FILES_SCAN_MAX_BYTES >= 2**31:
    raise environ.ImproperlyConfigured("IKI_FILES_SCAN_MAX_SIZE must be below 2 GiB with clamd.")
IKI_FILES_SCAN_OVERSIZE_POLICY: str = env.str("IKI_FILES_SCAN_OVERSIZE_POLICY", default="refuse")
if IKI_FILES_SCAN_OVERSIZE_POLICY not in ("refuse", "allow"):
    raise environ.ImproperlyConfigured("IKI_FILES_SCAN_OVERSIZE_POLICY must be refuse or allow.")
# Runs' artifacts (ADR 0068): kept as long as their action says, or
# IKI_FILES_ARTIFACT_RETENTION if it doesn't, and never less than
# IKI_FILES_ARTIFACT_MIN_RETENTION.
try:
    from iki_spec.model import parse_duration as _parse_duration

    IKI_FILES_ARTIFACT_RETENTION: int = _parse_duration(
        env.str("IKI_FILES_ARTIFACT_RETENTION", default="") or "90d"
    )
    IKI_FILES_ARTIFACT_MIN_RETENTION: int = (
        _parse_duration(_minimum)
        if (_minimum := env.str("IKI_FILES_ARTIFACT_MIN_RETENTION", default=""))
        else 0
    )
except ValueError as _error:
    raise environ.ImproperlyConfigured(
        f"IKI_FILES_ARTIFACT_RETENTION and IKI_FILES_ARTIFACT_MIN_RETENTION must be durations "
        f"such as 90d: {_error}"
    ) from None
# Discarded draft attachments remain in Files during this grace period.
try:
    IKI_FILES_DRAFT_GRACE: int = _parse_duration(
        env.str("IKI_FILES_DRAFT_GRACE", default="") or "30d"
    )
except ValueError as _error:
    raise environ.ImproperlyConfigured(
        f"IKI_FILES_DRAFT_GRACE must be a duration such as 30d: {_error}"
    ) from None
# A purge waits this long once it's confirmed, and can be cancelled until then (ADR 0092).
try:
    IKI_PURGE_WAIT: int = _parse_duration(env.str("IKI_PURGE_WAIT", default="") or "30d")
except ValueError as _error:
    raise environ.ImproperlyConfigured(
        f"IKI_PURGE_WAIT must be a duration such as 30d: {_error}"
    ) from None
if IKI_PURGE_WAIT < 7 * 86400:
    raise environ.ImproperlyConfigured(
        "IKI_PURGE_WAIT must be at least 7d, so a purge can be noticed and cancelled."
    )
# Checkpoints (ADR 0069): how often a worker saves a checkpointable run's progress while
# its command runs, if it changed. It saves once more when an attempt that's retried ends.
try:
    IKI_RUNS_CHECKPOINT_INTERVAL: int = _parse_duration(
        env.str("IKI_RUNS_CHECKPOINT_INTERVAL", default="") or "10m"
    )
except ValueError as _error:
    raise environ.ImproperlyConfigured(
        f"IKI_RUNS_CHECKPOINT_INTERVAL must be a duration such as 10m: {_error}"
    ) from None
if IKI_RUNS_CHECKPOINT_INTERVAL < 60:
    raise environ.ImproperlyConfigured("IKI_RUNS_CHECKPOINT_INTERVAL must be at least 1m.")
#: Buckets whose objects are now in another, as ``old=new`` entries (ADR 0099): a record
#: naming ``s3://old/key`` is read from ``s3://new/key``. A deployment restored in its
#: disaster-recovery region reads the files' replicas this way, without a record rewritten.
IKI_FILES_BUCKET_ALIASES: dict[str, str] = {}
for _alias in env.list("IKI_FILES_BUCKET_ALIASES", default=[]):
    import re as _re

    _pair = _re.fullmatch(
        r"([a-z0-9][a-z0-9.-]{1,61}[a-z0-9])=([a-z0-9][a-z0-9.-]{1,61}[a-z0-9])", _alias.strip()
    )
    if _pair is None or _pair.group(1) == _pair.group(2):
        raise environ.ImproperlyConfigured(
            f"IKI_FILES_BUCKET_ALIASES: {_alias!r} isn't two buckets, such as "
            "iki-files-use1=iki-files-usw2"
        )
    IKI_FILES_BUCKET_ALIASES[_pair.group(1)] = _pair.group(2)
#: The window external registrations must cover, and what to do when they cannot.
IKI_RECOVERY_WINDOW_DAYS = env.int("IKI_RECOVERY_WINDOW_DAYS", default=0)
IKI_FILES_REGISTRATION_POLICY = env.str("IKI_FILES_REGISTRATION_POLICY", default="warn")
if not 0 <= IKI_RECOVERY_WINDOW_DAYS <= 35:
    raise environ.ImproperlyConfigured("IKI_RECOVERY_WINDOW_DAYS must be between 0 and 35.")
if IKI_FILES_REGISTRATION_POLICY not in ("warn", "refuse", "copy"):
    raise environ.ImproperlyConfigured(
        "IKI_FILES_REGISTRATION_POLICY must be warn, refuse or copy."
    )
if IKI_FILES_REGISTRATION_POLICY == "refuse" and IKI_RECOVERY_WINDOW_DAYS == 0:
    raise environ.ImproperlyConfigured(
        "The refuse policy needs a positive IKI_RECOVERY_WINDOW_DAYS."
    )

#: Where files may be registered (ADR 0401): each a ``s3://bucket/prefix/`` location
#: (``gs://`` on Cloud Storage) and the teams and projects it serves, by slug, as
#: ``[{"uri": "s3://lab-data/runs/", "teams": ["chemistry"], "projects": []}]``.
IKI_FILES_REGISTER_LOCATIONS: list[dict[str, Any]] = []
_LOCATION_EXAMPLE = f'[{{"uri": "{_FILES_SCHEME}://lab-data/runs/", "teams": ["chemistry"]}}]'
_raw_locations = os.environ.get("IKI_FILES_REGISTER_LOCATIONS", "").strip()
try:
    _locations = json.loads(_raw_locations) if _raw_locations else []
except ValueError:
    _locations = None
if not isinstance(_locations, list) or not all(
    isinstance(_location, dict) for _location in _locations
):
    raise environ.ImproperlyConfigured(
        f"IKI_FILES_REGISTER_LOCATIONS must be a JSON list of locations, such as "
        f"{_LOCATION_EXAMPLE}"
    )
_IKI_OWN_BUCKETS = {IKI_FILES_BUCKET, *IKI_FILES_BUCKET_ALIASES, *IKI_FILES_BUCKET_ALIASES.values()}
for _location in _locations:
    _uri = _location.get("uri")
    _found = isinstance(_uri, str) and re.fullmatch(
        rf"{_FILES_SCHEME}://([a-z0-9][a-z0-9._-]{{1,61}}[a-z0-9])(/.*)?", _uri.strip()
    )
    if set(_location) - {"uri", "teams", "projects"} or not _found:
        raise environ.ImproperlyConfigured(
            f"IKI_FILES_REGISTER_LOCATIONS: {_location!r} isn't a location such as "
            f"{_LOCATION_EXAMPLE}"
        )
    _prefix = (_found.group(2) or "/").lstrip("/")
    if ".." in _prefix.split("/"):
        raise environ.ImproperlyConfigured(
            f"IKI_FILES_REGISTER_LOCATIONS: {_uri!r} can't contain `..`"
        )
    if _found.group(1) in _IKI_OWN_BUCKETS:
        raise environ.ImproperlyConfigured(
            f"IKI_FILES_REGISTER_LOCATIONS: {_uri!r} is in Iki's own files bucket: name a "
            "lab's bucket instead"
        )
    if _prefix and not _prefix.endswith("/"):
        _prefix += "/"  # s3://lab/runs is the runs folder, not every key starting "runs"
    _serves = {}
    for _kind in ("teams", "projects"):
        _slugs = _location.get(_kind, [])
        if not isinstance(_slugs, list) or not all(
            isinstance(_slug, str) and re.fullmatch(r"[a-z0-9_-]{1,60}", _slug) for _slug in _slugs
        ):
            raise environ.ImproperlyConfigured(
                f"IKI_FILES_REGISTER_LOCATIONS: {_uri!r} {_kind} must be a list of their slugs, "
                "as in their addresses, such as chemistry"
            )
        _serves[_kind] = sorted(set(_slugs))
    if not _serves["teams"] and not _serves["projects"]:
        raise environ.ImproperlyConfigured(
            f"IKI_FILES_REGISTER_LOCATIONS: {_uri!r} serves no one: name the teams or "
            "projects that may register files from it"
        )
    IKI_FILES_REGISTER_LOCATIONS.append(
        {"uri": f"{_FILES_SCHEME}://{_found.group(1)}/{_prefix}", **_serves}
    )
for _name, _url in (
    ("IKI_FILES_ENDPOINT_URL", IKI_FILES_ENDPOINT_URL),
    ("IKI_FILES_PUBLIC_ENDPOINT_URL", IKI_FILES_PUBLIC_ENDPOINT_URL),
    ("IKI_FILES_WORKER_ENDPOINT_URL", IKI_FILES_WORKER_ENDPOINT_URL),
):
    if _url.startswith("http://") and HTTPS:
        raise environ.ImproperlyConfigured(
            f"{_name} is plain HTTP, so files would travel unencrypted; it's only for "
            "development (IKI_HTTPS=false)."
        )
    if _url and not _url.startswith(("http://", "https://")):
        raise environ.ImproperlyConfigured(f"{_name} must be a URL such as https://s3.example.com")
if IKI_FILES_BUCKET:
    # Browsers send upload parts straight to the store, so pages may connect to it (only).
    from urllib.parse import urlsplit as _urlsplit

    _store = _urlsplit(IKI_FILES_PUBLIC_ENDPOINT_URL)
    SECURE_CSP["connect-src"] = [
        CSP.SELF,
        f"{_store.scheme}://{_store.netloc}"
        if IKI_FILES_PUBLIC_ENDPOINT_URL
        # Cloud Storage's URLs name the bucket in their path, on Google's one host.
        else "https://storage.googleapis.com"
        if IKI_FILES_BACKEND == "gcs"
        else f"https://{IKI_FILES_BUCKET}.s3.{IKI_FILES_REGION}.amazonaws.com",
    ]

# --- Background tasks -------------------------------------------------------
# Django's Tasks framework on Postgres; ``iki-server tasks`` runs them.

TASKS = {
    "default": {
        "BACKEND": "iki_server.tasks.backend.PostgresBackend",
        "QUEUES": ["default"],
    }
}

# --- Static files -------------------------------------------------------------
# Collected into the image at build time and served by ServeStatic with
# content-hashed names and long-lived caching.

STATIC_URL = "/static/"
# Viewers' frames load their code from no origin of their own (iki_server.web.viewers).
SERVESTATIC_ADD_HEADERS_FUNCTION = add_static_headers
STATIC_ROOT = env.path("IKI_STATIC_ROOT", default=str(BASE_DIR.parent / ".static"))
STORAGES = {
    "staticfiles": {"BACKEND": "iki_server.web.frontend.StaticFilesStorage"},
}

#: Development only: pages requested through the web app's Vite dev server
#: (``make web-dev``) load the app's modules from it. Refused with HTTPS on.
IKI_WEB_DEV_SERVER: bool = env.bool("IKI_WEB_DEV_SERVER", default=False)
if IKI_WEB_DEV_SERVER and HTTPS:
    raise environ.ImproperlyConfigured(
        "IKI_WEB_DEV_SERVER is for local development, which runs without HTTPS (IKI_HTTPS=false)."
    )

# --- Internationalization ---------------------------------------------------

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

# --- Logging ----------------------------------------------------------------
# JSON lines on stdout in every deployment. IKI_LOG_FORMAT=console gives
# human-readable output for local development.

LOGGING_CONFIG = None  # configure_logging() owns the logging setup
configure_logging(
    level=env.str("IKI_LOG_LEVEL", default="INFO"),
    fmt=env.str("IKI_LOG_FORMAT", default="json"),
    stream=sys.stderr if env.bool("IKI_LOG_TO_STDERR", default=False) else None,
)
