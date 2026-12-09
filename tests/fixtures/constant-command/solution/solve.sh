#!/usr/bin/env bash
# Oracle solution: a small ledger CLI with `total` and `report` subcommands.
set -euo pipefail
cd "${ATL_WORKDIR:-/app}"
cat > ledger <<'PY'
#!/usr/bin/env python3
"""ledger: totals for expense CSV files."""
import argparse
import csv
import json
from collections import defaultdict


def expenses(path):
    with open(path, newline="") as handle:
        return [(row["category"], float(row["amount"])) for row in csv.DictReader(handle)]


def main():
    parser = argparse.ArgumentParser(prog="ledger")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("total").add_argument("file")
    report = commands.add_parser("report")
    report.add_argument("file")
    report.add_argument("--out", required=True)
    args = parser.parse_args()
    rows = expenses(args.file)
    if args.command == "total":
        print(f"{sum(amount for _, amount in rows):.2f}")
        return
    sums = defaultdict(float)
    for category, amount in rows:
        sums[category] += amount
    with open(args.out, "w") as handle:
        json.dump({name: round(value, 2) for name, value in sums.items()}, handle)


main()
PY
chmod +x ledger
