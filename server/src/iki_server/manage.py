"""The ``iki-server`` command: Django's management commands for the Iki server."""

import os
import sys


def main() -> None:
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "iki_server.settings")
    if sys.argv[1:2] == ["deployment_preflight"]:
        # Keep stdout reserved for the report, including while Django starts up.
        os.environ["IKI_LOG_TO_STDERR"] = "true"
    from django.core.management import execute_from_command_line

    execute_from_command_line(sys.argv)


if __name__ == "__main__":
    main()
