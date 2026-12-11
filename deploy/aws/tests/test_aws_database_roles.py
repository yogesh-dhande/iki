"""create-database-roles.sh's master sign-in (ADR 0371), without AWS, a cluster or a database.

Fake aws, kubectl and curl stand in. The fake database behaves as RDS documents: a user
granted rds_iam signs in only with an IAM token (a password is refused as "PAM
authentication failed"); one without it signs in only with its password ("password
authentication failed" otherwise).
"""

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/create-database-roles.sh"
ROLES = SCRIPT.parents[2] / "sql/create-database-roles.sql"
TOKEN = "iam-token-for-iki_admin"

FAKE_AWS = r"""
import fcntl, json, os, sys
from pathlib import Path
state_file = Path(os.environ["FAKE_STATE"])
# Piped calls run at once: one at a time through the state.
lock = open(str(state_file) + ".lock", "w")
fcntl.flock(lock, fcntl.LOCK_EX)
state = json.loads(state_file.read_text())
args = sys.argv[1:]
state["calls"].append(args)
out = ""
if args[:2] == ["configure", "get"]:
    out = "eu-west-1"
elif args[:2] == ["secretsmanager", "get-secret-value"]:
    name = args[args.index("--secret-id") + 1]
    user = "iki" if name.endswith("migrator") else "iki_app"
    out = f"postgres://{user}:{'ab' * 16}@db.example.internal:5432/iki"
elif args[:2] == ["sts", "get-caller-identity"]:
    query = args[args.index("--query") + 1]
    out = "111111111111" if query == "Account" else "arn:aws:sts::111111111111:assumed-role/op/me"
elif args[:2] == ["rds", "describe-db-instances"]:
    query = args[args.index("--query") + 1]
    if "MasterUsername" in query:
        out = f"iki_admin\t{state['iam_enabled']}\t5432\tdb-ABCDEFGHIJ"
    else:
        state["polls"] += 1
        pending = "****" if state["polls"] < 2 and state["changed"] else "None"
        out = f"{'modifying' if pending != 'None' else 'available'}\t{pending}"
elif args[:2] == ["rds", "modify-db-instance"]:
    source = args[args.index("--cli-input-json") + 1]
    path = Path(source.removeprefix("file://"))
    state["request_mode"] = oct(path.stat().st_mode & 0o777)
    state["request_dir_mode"] = oct(path.parent.stat().st_mode & 0o777)
    state["request_path"] = str(path)
    request = json.loads(path.read_text())
    assert request["ApplyImmediately"] is True and request["DBInstanceIdentifier"] == "iki-test-x"
    state["password"] = request["MasterUserPassword"]
    state["changed"] = True
elif args[:2] == ["rds", "generate-db-auth-token"]:
    out = state["token"]
state_file.write_text(json.dumps(state))
if out:
    print(out)
"""

FAKE_KUBECTL = r"""
import fcntl, json, os, sys
from pathlib import Path
args = sys.argv[1:]
# Read what's piped in first: the call writing it may be waiting for the lock.
piped = sys.stdin.read() if "apply" in args or "--dry-run=client" in args else ""
state_file = Path(os.environ["FAKE_STATE"])
# Piped calls run at once: one at a time through the state.
lock = open(str(state_file) + ".lock", "w")
fcntl.flock(lock, fcntl.LOCK_EX)
state = json.loads(state_file.read_text())
args = sys.argv[1:]
state["calls"].append(["kubectl", *args])
out = ""
code = 0
words = [a for a in args if not a.startswith("-")]
if "apply" in args:
    if piped.lstrip().startswith("{"):
        state["sign_in"] = json.loads(piped)["stringData"]["PGPASSWORD"]
elif "create" in args and "--dry-run=client" in args:
    out = "kind: Secret"
elif "run" in words:
    given = next(a for a in args if a.startswith("--overrides="))
    overrides = json.loads(given.removeprefix("--overrides="))
    sql = next(e["value"] for e in overrides["spec"]["containers"][0]["env"] if e["name"] == "SQL")
    state["sql"].append(sql)
    given = state["sign_in"]
    if state["granted"]:
        ok, how = given == "iam-token-for-iki_admin", "PAM"
    else:
        ok, how = given == state["password"], "password"
    refusal = f'FATAL:  {how} authentication failed for user "iki_admin"'
    if ok:
        state["signed_in"].append("token" if given == "iam-token-for-iki_admin" else "password")
        if "GRANT rds_iam TO CURRENT_USER" in sql and state["grant_works"]:
            state["granted"] = True
        log = "ok"
        if "master_signs_in_with_iam_only" in sql:
            flag = "t" if state["granted"] else "f"
            log = f" master_signs_in_with_iam_only \n{'-' * 31}\n {flag}\n(1 row)"
        state["phase"], state["log"] = "Succeeded", log
    else:
        state["phase"], state["log"] = "Failed", "psql: error: connection failed: " + refusal
elif "get" in words and "pod" in words:
    out = state["phase"]
elif "logs" in words:
    out = state["log"]
state_file.write_text(json.dumps(state))
if out:
    print(out)
sys.exit(code)
"""


@pytest.fixture
def bin_dir(tmp_path: Path) -> Path:
    fakes = tmp_path / "bin"
    fakes.mkdir()
    for name, body in {"aws": FAKE_AWS, "kubectl": FAKE_KUBECTL}.items():
        (fakes / name).write_text(f"#!{sys.executable}\n{body}")
        (fakes / name).chmod(0o700)
    (fakes / "curl").write_text("#!/bin/sh\necho '-----BEGIN CERTIFICATE-----'\n")
    (fakes / "curl").chmod(0o700)
    (fakes / "sleep").write_text("#!/bin/sh\n")
    (fakes / "sleep").chmod(0o700)
    return fakes


def run(
    tmp_path: Path, bin_dir: Path, **state: Any
) -> tuple[subprocess.CompletedProcess[str], Any]:
    initial = {
        "calls": [],
        "sql": [],
        "signed_in": [],
        "granted": False,
        "grant_works": True,
        "iam_enabled": "True",
        "password": "nobody-knows-the-first-one",
        "token": TOKEN,
        "changed": False,
        "polls": 0,
        "sign_in": "",
        "phase": "",
        "log": "",
        **state,
    }
    state_file = tmp_path / "state.json"
    state_file.write_text(json.dumps(initial))
    done = subprocess.run(  # noqa: S603 - the script under test
        ["/bin/bash", str(SCRIPT), "iki-test-x"],
        cwd=tmp_path,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        env={
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "FAKE_STATE": str(state_file),
            "HOME": str(tmp_path),
        },
        check=False,
    )
    return done, json.loads(state_file.read_text())


def command_lines(state: Any) -> str:
    return "\n".join(" ".join(call) for call in state["calls"])


def test_the_first_run_grants_rds_iam_with_a_password_only_it_knows(
    tmp_path: Path, bin_dir: Path
) -> None:
    done, state = run(tmp_path, bin_dir)
    assert done.returncode == 0, done.stderr
    once = state["password"]
    assert once != "nobody-knows-the-first-one" and len(once) == 64
    # Set from a file only this user could read, deleted straight after: never in argv.
    assert state["request_mode"] == "0o600" and state["request_dir_mode"] == "0o700"
    assert not Path(state["request_path"]).exists()
    assert once not in command_lines(state) and once not in done.stdout + done.stderr
    # The password signed in once, to grant rds_iam; then it was refused; the rest was IAM.
    assert state["signed_in"] == ["password", "token"]
    assert state["sql"][1].endswith("GRANT rds_iam TO CURRENT_USER;")
    assert state["granted"]
    assert "no longer signs in" in done.stdout and "Roles iki and iki_app are ready" in done.stdout


def test_a_master_already_granted_rds_iam_needs_no_password(tmp_path: Path, bin_dir: Path) -> None:
    # Run again, or on a restored database, which keeps its source's grant.
    done, state = run(tmp_path, bin_dir, granted=True)
    assert done.returncode == 0, done.stderr
    assert not any(c[:2] == ["rds", "modify-db-instance"] for c in state["calls"])
    assert state["signed_in"] == ["token", "token"]
    assert state["sql"][-1] == (
        ROLES.read_text().rstrip("\n") + "\nSELECT pg_has_role(current_user, 'rds_iam', 'member') "
        "AS master_signs_in_with_iam_only;"
    )
    assert "Roles iki and iki_app are ready" in done.stdout


def test_a_refused_token_is_never_answered_with_a_password(tmp_path: Path, bin_dir: Path) -> None:
    # The master signs in only with tokens, and the operator's is refused (no rds-db:connect):
    # setting a password wouldn't help, so none is set.
    done, state = run(tmp_path, bin_dir, granted=True, token="a-token-without-rds-db-connect")
    assert done.returncode == 1
    assert (
        "rds-db:connect on arn:aws:rds-db:eu-west-1:111111111111:dbuser:db-ABCDEFGHIJ/iki_admin"
        in (done.stderr)
    )
    assert not any(c[:2] == ["rds", "modify-db-instance"] for c in state["calls"])


def test_it_stops_if_the_password_still_signs_in_after_the_grant(
    tmp_path: Path, bin_dir: Path
) -> None:
    done, _ = run(tmp_path, bin_dir, grant_works=False)
    assert done.returncode == 1
    assert "still signs in" in done.stderr
    assert "Roles iki and iki_app are ready" not in done.stdout


def test_it_refuses_a_database_with_iam_authentication_off(tmp_path: Path, bin_dir: Path) -> None:
    done, state = run(tmp_path, bin_dir, iam_enabled="False")
    assert done.returncode == 1 and "IAM authentication off" in done.stderr
    assert not any(c[:1] == ["kubectl"] for c in state["calls"])
