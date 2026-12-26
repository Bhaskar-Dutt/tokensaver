"""Print one customer's fake records from the seeded mock account service (add-live-data-bypass).

    uv run python scripts/demo_accounts.py --seed 7 --customer C-0001

All data is made up: the same seed always prints the same records.
"""

import argparse
import sys

from tokensaver.accounts import MockAccountService, render_customer_block
from tokensaver.accounts.mock import DEFAULT_CUSTOMERS


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--customers", type=int, default=DEFAULT_CUSTOMERS)
    parser.add_argument("--customer", default="C-0001", help="customer id, e.g. C-0001")
    args = parser.parse_args(argv)

    service = MockAccountService(args.seed, customers=args.customers)
    records = service.records(args.customer)
    if records is None:
        print(
            f"error: no customer {args.customer} (ids run from C-0001 to C-{args.customers:04d})",
            file=sys.stderr,
        )
        return 1
    print(
        f"Mock account service, seed {args.seed}, {args.customers} customers (all data is fake)\n"
    )
    print(render_customer_block(records))
    return 0


if __name__ == "__main__":
    sys.exit(main())
