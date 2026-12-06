"""The ``iki-server`` command: Django's management commands for the Iki server."""

import os
import sys


def main() -> None:
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "iki_server.settings")
    if len(sys.argv) > 1 and sys.argv[1] in {
        "deployment_preflight",
        "database_cutover",
        "rollback_point",
    }:
        # Keep stdout reserved for the report, including while Django starts up.
        os.environ["IKI_LOG_TO_STDERR"] = "true"
    from django.core.management import execute_from_command_line

    execute_from_command_line(sys.argv)


if __name__ == "__main__":
    main()
