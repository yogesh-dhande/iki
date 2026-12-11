"""Access the publisher credential with the recovery identity only."""

import base64
import re
import secrets
from collections.abc import Mapping
from typing import Any, cast

import boto3
import google.auth
from google.auth.transport.requests import AuthorizedSession
from psycopg.conninfo import make_conninfo

from iki_server.core.standby_transport import check_password, publisher_options
from iki_server.google_http import credential_request, restrict_google_session

_AWS_SECRET = re.compile(
    r"arn:[a-z0-9-]+:secretsmanager:([a-z0-9-]+):(\d{12}):secret:[a-zA-Z0-9/_+=.@-]+"
)
_GCP_SECRET = re.compile(r"projects/([a-z][a-z0-9-]+)/secrets/[a-zA-Z0-9_-]+")
_GOOGLE = "https://secretmanager.googleapis.com/v1/"


def _aws_region(name: str) -> str:
    match = _AWS_SECRET.fullmatch(name)
    if not match:
        raise ValueError("Supply a recovery AWS Secrets Manager ARN.")
    region, account = match.groups()
    if boto3.client("sts", region_name=region).get_caller_identity()["Account"] != account:
        raise ValueError("Use the recovery AWS identity to access its publisher secret.")
    return region


def _google_request(
    method: str, path: str, body: Mapping[str, object] | None = None
) -> dict[str, Any]:
    credentials, _ = google.auth.default(
        scopes=["https://www.googleapis.com/auth/cloud-platform"], request=credential_request()
    )
    with AuthorizedSession(  # type: ignore[no-untyped-call]
        credentials, auth_request=credential_request(), refresh_timeout=5
    ) as session:
        restrict_google_session(session)
        response = session.request(  # type: ignore[no-untyped-call]
            method, _GOOGLE + path, json=body, timeout=(3, 5), allow_redirects=False
        )
        response.raise_for_status()
        return cast(dict[str, Any], response.json())


def read(provider: str, name: str, *, version: str) -> str:
    try:
        if provider == "aws":
            password = boto3.client(
                "secretsmanager", region_name=_aws_region(name)
            ).get_secret_value(SecretId=name, VersionId=version)["SecretString"]
        elif provider == "gcp" and _GCP_SECRET.fullmatch(name) and version.isdecimal():
            response = _google_request("GET", f"{name}/versions/{version}:access")
            password = base64.b64decode(response["payload"]["data"]).decode()
        else:
            raise ValueError("Supply a version of the recovery Cloud SQL publisher secret.")
        if not isinstance(password, str):
            raise ValueError("The recovery secret has no password.")
        check_password(password)
    except Exception:
        raise ValueError("Could not read the recovery-owned publisher secret version.") from None
    return password


def issue(provider: str, name: str) -> tuple[str, str]:
    """Generate a credential in memory and persist it only as a recovery secret version."""
    password = secrets.token_urlsafe(32)
    try:
        if provider == "aws":
            reply = boto3.client("secretsmanager", region_name=_aws_region(name)).put_secret_value(
                SecretId=name, SecretString=password
            )
            version = reply["VersionId"]
        elif provider == "gcp" and _GCP_SECRET.fullmatch(name):
            reply = _google_request(
                "POST",
                f"{name}:addVersion",
                {"payload": {"data": base64.b64encode(password.encode()).decode()}},
            )
            version = reply["name"].rsplit("/", 1)[-1]
        else:
            raise ValueError("Supply a recovery-owned publisher secret.")
    except Exception:
        raise ValueError("Could not create a version of the recovery publisher secret.") from None
    if not isinstance(version, str):
        raise ValueError("The recovery secret store did not return a version.")
    return password, version


def connection_string(conninfo: str, provider: str, name: str, version: str) -> str:
    if "password" in publisher_options(conninfo):
        raise ValueError("Keep the publisher password in the recovery secret store.")
    return make_conninfo(conninfo, password=read(provider, name, version=version))
