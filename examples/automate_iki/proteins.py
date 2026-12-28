"""Read every page of a project search and check the first match's signatures."""

# ruff: noqa: T201 - command output

import argparse

import iki


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("project")
    parser.add_argument("query")
    parser.add_argument("--type", default="iki/protein.Protein")
    parser.add_argument("--limit", type=int, default=50)
    args = parser.parse_args()
    with iki.Client(scopes=["read"]) as client:
        matches = client.entities.search(
            args.type, project=args.project, q=args.query, limit=args.limit
        )
        for index, hit in enumerate(matches):
            print(hit["hrid"], hit["revision"])
            if index == 0:
                report = client.signatures.list(hit["hrid"], verify=True)
                for problem in report["missing"]:
                    print(problem)
                for signature in report["signatures"]:
                    verification = signature["verification"]
                    if verification:
                        print(signature["manifestation"], verification["valid"])


if __name__ == "__main__":
    main()
