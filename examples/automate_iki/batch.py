"""Run one calculation per protein and read the results in input order."""

# ruff: noqa: T201 - command output

import argparse

import iki


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("project")
    parser.add_argument("proteins", nargs="+")
    parser.add_argument("--action", default="iki/protein.compute_properties")
    args = parser.parse_args()
    with iki.Client(scopes=["read", "write", "run"]) as client:
        runs = client.runs.start_each(
            args.action,
            args.proteins,
            each="protein",
            project=args.project,
            reason="Weights for the summary table",
        )
        for run in client.runs.wait(runs, timeout=3600):
            print(run["hrid"], run["status"])


if __name__ == "__main__":
    main()
