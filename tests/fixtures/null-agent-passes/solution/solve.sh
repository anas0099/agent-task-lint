#!/usr/bin/env bash
# Oracle solution: rewrite stats.py with a correct median.
set -euo pipefail
cd "${ATL_WORKDIR:-/app}"
cat > stats.py <<'PY'
"""Print the median of the numbers in numbers.txt."""

import statistics
from pathlib import Path


def main() -> None:
    path = Path(__file__).with_name("numbers.txt")
    print(float(statistics.median(float(t) for t in path.read_text().split())))


if __name__ == "__main__":
    main()
PY
