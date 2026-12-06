"""Verify dependencies that keep the dev cluster's startup ordered."""

import ast
from pathlib import Path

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
