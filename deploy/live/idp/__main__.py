"""Opt-in identity-provider setup and checks."""

import argparse
import sys

from .config import PROVIDERS, LiveIdpError, configure
from .entra import Entra
from .okta import Okta


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("setup", "check"))
    parser.add_argument("--provider", required=True, choices=PROVIDERS)
    parser.add_argument("--remove", action="store_true")
    args = parser.parse_args()
    if args.remove and args.action != "setup":
        parser.error("--remove is for setup")
    try:
        configure(args.provider)
        provider = Okta() if args.provider == "okta" else Entra()
        if args.action == "setup":
            if args.remove:
                provider.remove()
            else:
                provider.setup()
        else:
            from .browser import check_dev

            check_dev(provider, args.provider)
    except LiveIdpError as error:
        sys.stderr.write(f"{error}\n")
        return 1
    sys.stdout.write(f"Live {args.provider} {args.action} completed.\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
