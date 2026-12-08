#!/usr/bin/env bash
# Oracle solution.
set -euo pipefail
cd "${ATL_WORKDIR:-/app}"
printf 'hello, world\n' > hello.txt
