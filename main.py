"""Sandbox entrypoint for predicted-crypto-race-01.

The grader runs this offline with no secrets. Its only job is to copy the
committed PREDICTED.json (the bind-by-receipt file for the live agent)
into the output directory, byte for byte, so the scorer can read the
agent's signed window snapshot from predicted.gg.
"""

import os
import shutil
from pathlib import Path


def output_directory() -> Path:
    for name in ("MAKEFUN_OUTPUT_DIR", "MAKEFUN_BOT_DIR"):
        value = os.environ.get(name, "").strip()
        if value:
            return Path(value)
    return Path("/output")


def main() -> int:
    source = Path(__file__).resolve().parent / "PREDICTED.json"
    destination_dir = output_directory()
    destination_dir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, destination_dir / "PREDICTED.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
