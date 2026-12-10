"""Split-conformal calibration of the self-consistency score.

nonconformity s = 1 - agreement (0 = every sampled candidate agreed with the answer).
Calibrate on answers known to be CORRECT: tau = the ceil((1-alpha)(m+1))-th smallest score. At serving
time an answer with s <= tau is accepted. Guarantee (exchangeability): a new *correct* answer is
accepted with probability >= 1 - alpha. This is a recall guarantee, not a precision guarantee - report
precision-at-accept separately (eval/calibrate.py does)."""
from __future__ import annotations

import math
import random


def conformal_threshold(correct_scores: list[float], alpha: float = 0.1) -> float:
    m = len(correct_scores)
    if m == 0:
        return 1.0
    k = math.ceil((1 - alpha) * (m + 1))
    if k > m:          # not enough calibration data for this alpha: only the trivial threshold is valid
        return 1.0
    return sorted(correct_scores)[k - 1]


def evaluate_split(records: list[dict], alpha: float = 0.1, seed: int = 0, cal_frac: float = 0.5) -> dict:
    """records: [{correct: bool, nonconformity: float}]. Returns tau + held-out recall / precision / coverage."""
    rng = random.Random(seed)
    recs = records[:]
    rng.shuffle(recs)
    cut = int(len(recs) * cal_frac)
    cal, test = recs[:cut], recs[cut:]
    tau = conformal_threshold([r["nonconformity"] for r in cal if r["correct"]], alpha)
    accepted = [r for r in test if r["nonconformity"] <= tau]
    correct_test = [r for r in test if r["correct"]]
    return {
        "alpha": alpha, "tau": tau, "n_cal": len(cal), "n_cal_correct": sum(r["correct"] for r in cal), "n_test": len(test),
        "accept_rate": len(accepted) / len(test) if test else None,
        "recall_of_correct": (sum(r["nonconformity"] <= tau for r in correct_test) / len(correct_test)) if correct_test else None,
        "precision_at_accept": (sum(r["correct"] for r in accepted) / len(accepted)) if accepted else None,
        "accuracy_without_abstention": (sum(r["correct"] for r in test) / len(test)) if test else None,
    }
