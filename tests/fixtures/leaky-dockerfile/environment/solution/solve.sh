#!/usr/bin/env bash
# Oracle solution: hash the payload with the standard library.
set -euo pipefail
cd "${ATL_WORKDIR:-/app}"
python3 -c "import hashlib, pathlib; print(hashlib.sha256(pathlib.Path('data/payload.txt').read_bytes()).hexdigest())" > checksum.txt
