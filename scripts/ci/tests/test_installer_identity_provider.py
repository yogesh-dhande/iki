"""The one-machine installer's sign-in policy, from the bootstrap file to the web pod."""

import json
import socket
import ssl
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from deploy.installer import install
from test_installer_external_objects import authority, pem
from test_installer_install import RELEASE, helm_template, package, parse, private


@pytest.mark.parametrize(
    ("issuer", "networks", "hint"),
    [
        ("https://10.0.2.2/lab", (), "--identity-provider-network"),
        ("https://[fd00::1]/lab", (), "--identity-provider-network"),
        ("https://192.0.2.50:8443/lab", (), "--identity-provider-network"),
        ("https://10.0.2.2", ("10.0.3.0/24",), "--identity-provider-network"),
        ("https://127.0.0.1", ("127.0.0.1/32",), "loopback"),
        ("https://169.254.169.254", ("0.0.0.0/0",), "link-local"),
        ("https://secret@10.0.2.2", (), "HTTPS"),
        ("https://10.0.2.2:65536/", (), "HTTPS"),
    ],
)
def test_provider_policy_is_checked_before_changing_the_machine(
    tmp_path: Path, issuer: str, networks: tuple[str, ...], hint: str
) -> None:
    options = [arg for network in networks for arg in ("--identity-provider-network", network)]
    args = parse(tmp_path, *options, access="organization")
    private(args.bootstrap_config, json.dumps({"protocol": "oidc", "issuer": issuer}))
    subject = install.Installer(
        args,
        package=package(tmp_path),
        paths=install.Paths(tmp_path / "root"),
        runner=lambda *a, **k: pytest.fail(f"unexpected command {a}"),
    )
    with pytest.raises(install.InstallError, match=hint) as error:
        subject.install()
    assert issuer not in str(error.value) and "secret" not in str(error.value)
    assert not subject.paths.state.exists()


def test_provider_networks_and_trust_reach_the_sign_in_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ca = pem(authority("Lab identity provider CA")[0]).decode("ascii")
    args = parse(
        tmp_path,
        "--identity-provider-network",
        "10.0.2.2/32",
        "--identity-provider-network",
        "10.0.3.0/24",
        "--identity-provider-ca-file",
        str(private(tmp_path / "provider.pem", ca)),
        access="organization",
    )
    private(
        args.bootstrap_config,
        json.dumps({"protocol": "oidc", "issuer": "https://10.0.2.2:8443/lab"}),
    )
    subject = install.Installer(
        args, package=package(tmp_path), paths=install.Paths(tmp_path / "root")
    )
    connect = MagicMock()
    monkeypatch.setattr(socket, "create_connection", connect)
    monkeypatch.setattr(ssl.SSLContext, "wrap_socket", MagicMock())
    subject.check_inputs()
    connect.assert_called_once_with(("10.0.2.2", 8443), timeout=5)
    chosen = subject.settings
    assert install.Settings.from_args(chosen.arguments()) == chosen
    assert install.Settings(**chosen.record()) == chosen
    assert "CERTIFICATE" not in json.dumps(chosen.record())
    values = install.iki_values(chosen, RELEASE, file_ca=False)
    docs = helm_template(values, tmp_path)
    policies = {d["metadata"]["name"]: d for d in docs if d["kind"] == "NetworkPolicy"}
    policy = policies["iki-web-identity-provider"]["spec"]
    assert policy["podSelector"]["matchLabels"]["app.kubernetes.io/component"] == "web"
    [rule] = policy["egress"]
    assert rule["ports"] == [{"protocol": "TCP", "port": 8443}]
    assert rule["to"] == [{"ipBlock": {"cidr": c}} for c in ("10.0.2.2/32", "10.0.3.0/24")]
    web = next(d for d in docs if d["kind"] == "Deployment" and d["metadata"]["name"] == "iki-web")
    pod = web["spec"]["template"]["spec"]
    container = pod["containers"][0]
    env = {e["name"]: e.get("value") for e in container["env"]}
    assert env["IKI_IDENTITY_PROVIDER_CA_FILE"] == "/etc/iki/identity-provider-ca/ca.crt"
    assert {m["name"]: m for m in container["volumeMounts"]}["identity-provider-ca"]["readOnly"]
    volume = next(v for v in pod["volumes"] if v["name"] == "identity-provider-ca")
    assert volume["secret"]["secretName"] == install.IDENTITY_PROVIDER_CA


def test_saml_checks_only_fetched_metadata(monkeypatch: pytest.MonkeyPatch) -> None:
    inline = {"protocol": "saml", "metadata_xml": "<EntityDescriptor/>"}
    assert install.check_identity_provider(inline, (), None) == 443
    remote = {"protocol": "saml", "metadata_url": "https://10.0.2.2/metadata"}
    with pytest.raises(install.InstallError, match="--identity-provider-network"):
        install.check_identity_provider(remote, (), None)
    monkeypatch.setattr(socket, "create_connection", MagicMock())
    monkeypatch.setattr(
        ssl.SSLContext, "wrap_socket", MagicMock(side_effect=ssl.SSLError("secret"))
    )
    with pytest.raises(install.InstallError, match="--identity-provider-ca-file") as error:
        install.check_identity_provider(remote, ("10.0.2.2/32",), None)
    assert "secret" not in str(error.value)
