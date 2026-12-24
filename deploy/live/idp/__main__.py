"""Opt-in identity-provider setup and checks."""

import argparse
import sys
from contextlib import nullcontext

from .config import PROVIDERS, LiveIdpError, LiveIdpUnavailableError, configure
from .entra import Entra
from .okta import Okta


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("setup", "check"))
    parser.add_argument("--provider", required=True, choices=PROVIDERS)
    parser.add_argument("--remove", action="store_true")
    parser.add_argument("--scim", action="store_true", help="use a temporary dev-only SCIM tunnel")
    args = parser.parse_args()
    if args.remove and args.action != "setup":
        parser.error("--remove is for setup")
    if args.scim and args.action != "check":
        parser.error("--scim is for check")
    try:
        configure(args.provider)
        provider = Okta() if args.provider == "okta" else Entra()
        if args.action == "setup":
            if args.remove:
                provider.remove()
            else:
                provider.setup()
        elif args.scim:
            from .scim import check_dev_scim

            try:
                check_dev_scim(args.provider, provider)
            except LiveIdpUnavailableError as error:
                sys.stdout.write(f"Skipped SCIM provisioning. {error}\n")
        else:
            from .browser import check_dev

            with provider.temporary_oidc_secret() if isinstance(provider, Okta) else nullcontext():
                check_dev(provider, args.provider)
    except LiveIdpError as error:
        sys.stderr.write(f"{error}\n")
        return 1
    except KeyboardInterrupt:
        sys.stderr.write("Interrupted the live IdP check.\n")
        return 130
    sys.stdout.write(f"Live {args.provider} {args.action} completed.\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
