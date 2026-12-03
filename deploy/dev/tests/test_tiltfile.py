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
