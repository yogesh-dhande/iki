"""The suite already runs these small numerical tests in parallel workers."""

import pytest


def pytest_configure(config: pytest.Config) -> None:
    # Set this before collection imports NumPy and SciPy, each with its own OpenBLAS.
    patch = pytest.MonkeyPatch()
    patch.setenv("OPENBLAS_NUM_THREADS", "1")
    config.add_cleanup(patch.undo)
