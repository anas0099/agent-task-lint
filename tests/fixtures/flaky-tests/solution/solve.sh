#!/usr/bin/env bash
# Oracle solution: count the level field (second column) of every log line.
set -euo pipefail
cd "${ATL_WORKDIR:-/app}"
python3 - <<'PY'
import json
from pathlib import Path

counts = dict.fromkeys(["DEBUG", "INFO", "WARNING", "ERROR"], 0)
for line in Path("logs/app.log").read_text().splitlines():
    fields = line.split()
    if len(fields) >= 2 and fields[1] in counts:
        counts[fields[1]] += 1
Path("level_counts.json").write_text(json.dumps(counts) + "\n")
PY
