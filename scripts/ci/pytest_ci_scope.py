"""Select PR tests and the complementary nightly suites before shard planning."""

import pytest

MIGRATION_FILES = {
    "test_core_plugin.py",
    "test_first_party_plugins.py",
    "test_first_party_uninstall.py",
    "test_migration_anchors.py",
    "test_plugin_migrations.py",
    "test_plugin_migrations_deploy.py",
    "test_signature_migrations.py",
}
MIGRATION_CASES = {
    "test_core.py::test_models_and_migrations_are_in_sync",
    "test_count_observation_history.py::test_legacy_count_requires_a_real_rescan_before_adjudication",
    "test_org.py::test_the_first_admin_from_before_org_roles_becomes_an_org_admin",
    "test_signature_bundles.py::test_offline_verification_reads_history_through_the_migrations_since",
}


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--ci-suite",
        choices=("pr", "pr-with-migrations", "nightly"),
        help="Run the PR selection, with migrations when affected, or the nightly suites.",
    )


def migration_case(nodeid: str) -> bool:
    if not nodeid.startswith("server/tests/"):
        return False
    test = nodeid.removeprefix("server/tests/")
    return test.split("::", 1)[0] in MIGRATION_FILES or test.split("[", 1)[0] in MIGRATION_CASES


def deferred_browser_case(item: pytest.Item) -> bool:
    if not isinstance(item, pytest.Function) or not hasattr(item, "callspec"):
        return False
    params = item.callspec.params
    dark = any(params.get(name) == "dark" for name in ("color_scheme", "scheme", "theme"))
    return dark and any(
        params.get(fixture) in ("firefox", "webkit") for fixture in ("browser", "detector_browser")
    )


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    suite = config.getoption("--ci-suite")
    if not suite:
        return
    keep: list[pytest.Item] = []
    drop: list[pytest.Item] = []
    for item in items:
        migration = migration_case(item.nodeid)
        dark = deferred_browser_case(item)
        if suite == "nightly":
            selected = migration or dark
        else:
            selected = not dark and (suite == "pr-with-migrations" or not migration)
        (keep if selected else drop).append(item)
    if drop:
        config.hook.pytest_deselected(items=drop)
    items[:] = keep
