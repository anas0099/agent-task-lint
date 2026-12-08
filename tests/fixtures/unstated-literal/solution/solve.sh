#!/usr/bin/env bash
# Oracle solution. It knows the hidden spec; the instruction does not share it.
set -euo pipefail
cd "${ATL_WORKDIR:-/app}"
cat > wordcount.py <<'PY'
import argparse
import json
from datetime import datetime, timezone
from pathlib import Path


def count_words(line: str) -> int:
    return len(line.split())


def build_report(text: str) -> dict:
    per_line = [count_words(line) for line in text.splitlines() if line.strip()]
    return {
        "per_line": per_line,
        "mean_words": round(sum(per_line) / len(per_line), 2),
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    root = Path(__file__).resolve().parent
    report = build_report((root / "input.txt").read_text())
    (root / "counts.txt").write_text("".join(f"{n}\n" for n in report["per_line"]))
    (root / "output").mkdir(exist_ok=True)
    (root / "output" / "word_counts.json").write_text(json.dumps(report))
    if args.json:
        print(json.dumps(report))


if __name__ == "__main__":
    main()
PY
python3 wordcount.py
