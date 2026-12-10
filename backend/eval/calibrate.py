"""Split-conformal calibration of the confidence threshold from an eval run made with --confidence.

    python -m eval.run_eval --provider gemini --configs E --confidence
    python -m eval.calibrate eval/results/<file>.json --alpha 0.1 --write
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import config  # noqa: E402
from app.conformal import conformal_threshold, evaluate_split  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("results")
    ap.add_argument("--alpha", type=float, default=0.1)
    ap.add_argument("--write", action="store_true", help="write the threshold to data/conformal.json for the API to use")
    args = ap.parse_args()
    data = json.loads(Path(args.results).read_text())
    recs = data.get("calibration") or []
    if not recs:
        sys.exit("No calibration records: run eval with --confidence and config E.")
    if not data.get("measurement"):
        print("!! results come from the mock provider; the threshold below is not meaningful.\n")
    tau = conformal_threshold([r["nonconformity"] for r in recs if r["correct"]], args.alpha)
    held = evaluate_split(recs, args.alpha)
    print(f"alpha={args.alpha}  full-sample tau={tau:.3f}  (n={len(recs)}, correct={sum(r['correct'] for r in recs)})")
    print("held-out split check:", json.dumps({k: (round(v, 3) if isinstance(v, float) else v) for k, v in held.items()}, indent=1))
    print("\nReminder: the guarantee is on RECALL of correct answers (>= 1-alpha accepted). precision_at_accept is empirical.")
    if args.write:
        config.CONFORMAL_FILE.parent.mkdir(parents=True, exist_ok=True)
        config.CONFORMAL_FILE.write_text(json.dumps({"threshold": tau, "alpha": args.alpha, "n": len(recs)}))
        print(f"wrote {config.CONFORMAL_FILE}")


if __name__ == "__main__":
    main()
