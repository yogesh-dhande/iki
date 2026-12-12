"""Build and run isolated server tools for plugin author tests."""

from __future__ import annotations

import os
import secrets
import subprocess
import sys
from pathlib import Path
from typing import TextIO
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from iki_cli import plugin_loading, plugin_sources
from iki_codegen import build as build_apps
from iki_spec.model import Plugin


def build(
    directory: Path,
    inputs: plugin_sources.Inputs,
    output: Path,
    err: TextIO,
    *,
    historical: bool = False,
) -> dict[str, Plugin] | None:
    """Builds the plugin and returns each manifest that went into the build."""
    dependencies = inputs.dependencies
    loaded = []
    for d in [directory, *dependencies]:
        others = [o for o in [directory, *dependencies] if o != d]
        result = plugin_loading.load(d, others, err, historical=historical, hrids=inputs.hrids)
        if result is None or result.plugin is None:
            return None
        loaded.append((result.plugin, d))
    try:
        build_apps(
            [p for p, _ in loaded],
            output,
            migrations={p.name: d / "migrations" for p, d in loaded},
            sources={p.name: d for p, d in loaded},
            settings={p.name: plugin_loading.defaults(p) for p, _ in loaded},
            hrids=inputs.hrids,
        )
    except ValueError as error:
        err.write(f"error: {error}.\n")
        return None
    return {p.name: p for p, _ in loaded}


class ScratchDatabase:
    """A database of its own on the given server, dropped after, passed or not."""

    def __init__(self, url: str, err: TextIO, *, purpose: str) -> None:
        self.url = url
        self.err = err
        self.name = f"iki_{purpose}_{secrets.token_hex(4)}"
        self.made = False
        #: Whether it couldn't be dropped.
        self.left = False

    def __enter__(self) -> str | None:
        import psycopg
        from psycopg import sql

        try:
            with psycopg.connect(self.url, autocommit=True) as connection:
                connection.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(self.name)))
        except psycopg.Error as error:
            self.err.write(
                f"error: couldn't make a scratch database on {_redacted_url(self.url)}: {error}\n"
            )
            return None
        self.made = True
        parts = urlsplit(self.url)
        # libpq lets a query parameter override the database named in the path.
        original = parse_qsl(parts.query, keep_blank_values=True)
        options = [(key, value) for key, value in original if key != "dbname"]
        return urlunsplit(parts._replace(path=f"/{self.name}", query=urlencode(options)))

    def __exit__(self, *_exc: object) -> None:
        if not self.made:
            return
        import psycopg
        from psycopg import sql

        try:
            with psycopg.connect(self.url, autocommit=True) as connection:
                connection.execute(
                    sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(self.name))
                )
        except psycopg.Error as error:
            self.left = True
            self.err.write(
                f"error: couldn't drop the scratch database {self.name} on "
                f"{_redacted_url(self.url)}: {error}. Drop it yourself with "
                f"`DROP DATABASE {self.name} WITH (FORCE)`.\n"
            )


def _redacted_url(url: str) -> str:
    """The URL without its password, to print."""
    parts = urlsplit(url)
    if parts.password is None:
        return url
    host = parts.hostname or ""
    netloc = f"{parts.username}@{host}" + (f":{parts.port}" if parts.port else "")
    return urlunsplit(parts._replace(netloc=netloc))


def run_server(
    module: str, build: Path, url: str, *arguments: str
) -> subprocess.CompletedProcess[str]:
    """Start the server tool with the compiled plugins on its import path."""
    env = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join(filter(None, [str(build), os.environ.get("PYTHONPATH")])),
        "PYTHONDONTWRITEBYTECODE": "1",
        "IKI_HARNESS_DATABASE_URL": url,
    }
    command = [sys.executable, "-m", module, *arguments]
    return subprocess.run(  # noqa: S603 - our own module, with this interpreter
        command,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
