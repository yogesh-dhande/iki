"""Check the dev cluster's image inputs and startup order."""

import ast
import re
from pathlib import Path

import yaml

TILTFILE = Path(__file__).resolve().parents[3] / "Tiltfile"


def test_tilt_deploys_maintenance_after_database_migrations() -> None:
    (maintenance,) = [
        node
        for node in ast.walk(ast.parse(TILTFILE.read_text()))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "k8s_resource"
        and node.args
        and isinstance(node.args[0], ast.Constant)
        and node.args[0].value == "iki-maintenance"
    ]
    (dependencies,) = [arg.value for arg in maintenance.keywords if arg.arg == "resource_deps"]
    assert "iki-migrate" in ast.literal_eval(dependencies)


def _resource(name: str) -> ast.Call:
    (resource,) = [
        node
        for node in ast.walk(ast.parse(TILTFILE.read_text()))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "k8s_resource"
        and node.args
        and isinstance(node.args[0], ast.Constant)
        and node.args[0].value == name
    ]
    return resource


def test_both_images_watch_plugins_and_ignore_runtime_staging() -> None:
    tree = ast.parse(TILTFILE.read_text())
    (ignores,) = [
        node.value
        for node in tree.body
        if isinstance(node, ast.Assign) and ast.unparse(node.targets[0]) == "image_ignores"
    ]
    assert {"**/iki_spec/plugin_runtime/.build.*", "**/iki_spec/plugin_runtime/*.whl"} <= set(
        ast.literal_eval(ignores)
    )
    builds = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and ast.unparse(node.func) == "custom_build"
    ]
    assert {ast.literal_eval(build.args[0]) for build in builds} == {"iki-server", "iki-worker"}
    for build in builds:
        options = {arg.arg: arg.value for arg in build.keywords}
        assert ast.unparse(options["ignore"]) == "image_ignores"
        assert "plugin_deps" in ast.unparse(options["deps"])


def test_the_worker_image_builds_without_waiting_for_the_web_pod_given_the_cpus() -> None:
    # The worker waits for its registration token, and Tilt builds a resource's image only once
    # the resource may start: a resource with nothing to wait for builds it beside the server's.
    worker = _resource("iki-worker")
    assert any(arg.arg == "resource_deps" for arg in worker.keywords)
    early = _resource("iki-worker-image")
    assert not any(arg.arg == "resource_deps" for arg in early.keywords)
    text = TILTFILE.read_text()
    assert "'name': 'iki-worker-image'" in text
    assert "'image': 'iki-worker'," in text
    # Only where Docker has the CPUs to build both images while the cluster starts: on a
    # 4-CPU runner both builds beside the cluster's start kept Shibboleth from being ready.
    (gate,) = [
        node
        for node in ast.walk(ast.parse(text))
        if isinstance(node, ast.If)
        and node.lineno < early.lineno <= (node.end_lineno or node.lineno)
    ]
    assert ast.unparse(gate.test) == "build_cpus >= 16"
    assert "docker info --format '{{.NCPU}}'" in text


def test_every_image_built_here_is_one_the_cluster_never_pulls() -> None:
    # `kind load` can return before the kubelet sees the image. Only names the policy matches
    # wait for it. Others go to docker.io, and `tilt ci` ends on the failed pull.
    built = {
        node.args[0].value
        for node in ast.walk(ast.parse(TILTFILE.read_text()))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in {"docker_build", "custom_build"}
        and isinstance(node.args[0], ast.Constant)
    }
    assert built == {"iki-server", "iki-worker", "iki-shibboleth"}
    dev = TILTFILE.parent / "deploy/dev"
    scripts = "\n".join(path.read_text() for path in dev.glob("**/*.sh"))
    loaded = set(re.findall(r'kind load docker-image "?([^\s"]+)', scripts))
    # A variable holds a reference assigned in the same scripts.
    named = {
        match[1] if (match := re.search(rf'^{ref[1:]}="([^"]+)', scripts, re.MULTILINE)) else ref
        for ref in loaded
    }
    assert "iki-worker-base:dev" in named
    assert all(isinstance(ref, str) and ref.startswith("iki-") for ref in built | named)
    policy, binding = yaml.safe_load_all((dev / "manifests/local-images.yaml").read_text())
    assert 'c.image.startsWith("iki-")' in policy["spec"]["variables"][0]["expression"]
    assert binding["spec"]["policyName"] == policy["metadata"]["name"]
    # up.sh applies it, and checks what the API server does to a pod before Tilt starts.
    assert "manifests/local-images.yaml" in (dev / "up.sh").read_text()
