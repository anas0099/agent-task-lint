#!/usr/bin/env bash
# Oracle solution.
set -euo pipefail
cd "${ATL_WORKDIR:-/app}"
cat > fizzbuzz.py <<'PY'
for number in range(1, 31):
    if number % 15 == 0:
        print("FizzBuzz")
    elif number % 3 == 0:
        print("Fizz")
    elif number % 5 == 0:
        print("Buzz")
    else:
        print(number)
PY
