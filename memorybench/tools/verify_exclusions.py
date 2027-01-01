"""Verify the pinned exclusions against the publisher CSV and local BEAM dataset."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import run

cfg = run.tomllib.loads((run.ROOT / "beam-full.toml").read_text(encoding="utf-8-sig"))
_, _, questions = run.prepare(cfg)
print(run.rel.verify_csv(Path(sys.argv[1]), questions))
