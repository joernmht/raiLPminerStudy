"""Could a short calibration pick the best workflow for a model? A check on existing records.

    python3 scripts/autofit_check.py

The idea (Joern, 2026-12-12): before a model is used, let it draft a handful of standard
problems in every workflow and keep the workflow that does best. Three questions decide
whether that can work, and the records of the study answer them without a new request:

1. **What is there to win?** Per model, the usable share of each workflow in Experiment 1
   (45 runs each), the best workflow, and the regret of a fixed default and of a random pick.
2. **How many probe runs does the choice need?** Draws of k runs per workflow from the
   Experiment 1 records of a model (without replacement), the workflow with the most usable
   answers is chosen (ties at random), and the regret is the gap to the best workflow's
   share. This is the best case: the probe is the target task itself.
3. **Does a probe on other problems transfer?** The public-benchmark check ran the same
   models and workflows on 30 word problems (ADR-0010). The workflow that does best there,
   by the validator's verdict or by the solved objective, is scored on Experiment 1.
4. **Is a coordinated workflow better than a repeated simple one?** The checks are automatic, so
   a run can be repeated until an answer is usable (added 2026-12-22 after a review).

Deterministic (seeded). Writes ``analysis/autofit.json``; decided in docs/adr/0011.
"""

from __future__ import annotations

import json
import random
import sys
from math import comb
from pathlib import Path
from statistics import median

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import benchmark_workflows_report as bwr

from genstudy.config import load_study

REPO = Path(__file__).resolve().parent.parent
STUDY = REPO / "studies" / "paper0_2026" / "study.toml"
WORKFLOWS = ("ZS", "CFC", "OE", "PS")
SEED = 20261212
DRAWS = 20000
PROBE_SIZES = (1, 2, 3, 5, 10, 15)


def repeat(spec) -> dict:
    """The alternative to a coordinated workflow: run the simple one again until an answer is usable.

    Per cell of Experiment 1 (15 replicates), the share of pairs of runs with at least one
    usable answer, averaged over the cells of a workflow, and the median time of one run.
    """
    rows = json.loads((spec.root / "analysis" / "summary.json").read_text(encoding="utf-8"))["rows"]
    out = {}
    for w in WORKFLOWS:
        mine = [r for r in rows if r["experiment"] == "exp1" and r["workflow"] == w]
        cells: dict[tuple, list[bool]] = {}
        for r in mine:
            cells.setdefault((r["model"], r["temperature"]), []).append(r["stage"] == "usable")
        two = [1 - comb(len(x) - sum(x), 2) / comb(len(x), 2) for x in cells.values()]
        out[w] = {"usable_in_one": round(sum(r["stage"] == "usable" for r in mine) / len(mine), 4),
                  "usable_in_two": round(sum(two) / len(two), 4),
                  "median_wall_s": round(median(r["wall_s"] for r in mine), 1),
                  "requests_per_run": round(sum(r["requests"] for r in mine) / len(mine), 2)}  # fmt: skip
    return out


def main() -> int:
    spec = load_study(STUDY)
    rows = json.loads((spec.root / "analysis" / "summary.json").read_text(encoding="utf-8"))["rows"]
    exp1 = [r for r in rows if r["experiment"] == "exp1"]
    models = sorted({r["model"] for r in exp1})
    usable = {(m, w): [r["stage"] == "usable" for r in exp1 if r["model"] == m and r["workflow"] == w]
              for m in models for w in WORKFLOWS}  # fmt: skip
    share = {k: sum(v) / len(v) for k, v in usable.items()}
    best = {m: max(share[m, w] for w in WORKFLOWS) for m in models}

    def regret(m: str, w: str) -> float:
        return best[m] - share[m, w]

    out: dict = {"draws": DRAWS, "seed": SEED, "models": {}}
    for m in models:
        out["models"][m] = {
            "share": {w: round(share[m, w], 4) for w in WORKFLOWS},
            "best": max(WORKFLOWS, key=lambda w: share[m, w]),
            "regret_random": round(sum(regret(m, w) for w in WORKFLOWS) / 4, 4),
            "regret_fixed": {w: round(regret(m, w), 4) for w in WORKFLOWS},
        }
    out["regret_random_mean"] = round(
        sum(v["regret_random"] for v in out["models"].values()) / len(models), 4)  # fmt: skip
    out["regret_fixed_mean"] = {
        w: round(sum(regret(m, w) for m in models) / len(models), 4) for w in WORKFLOWS}  # fmt: skip

    rng = random.Random(SEED)
    out["probe"] = {}
    for k in PROBE_SIZES:
        per_model = {}
        for m in models:
            total = 0.0
            for _ in range(DRAWS):
                hits = {w: sum(rng.sample(usable[m, w], k)) for w in WORKFLOWS}
                top = max(hits.values())
                total += regret(m, rng.choice([w for w in WORKFLOWS if hits[w] == top]))
            per_model[m] = round(total / DRAWS, 4)
        out["probe"][str(k)] = {"runs": 4 * k, "regret": per_model,
                                "regret_mean": round(sum(per_model.values()) / len(models), 4)}  # fmt: skip

    bench = bwr._rows(spec)
    out["transfer"] = {}
    for key in ("accepted_frozen", "ok_original"):
        per_model = {}
        for m in models:
            score = {w: sum(bool(r[key]) for r in bench if r["model"] == m and r["workflow"] == w)
                     for w in WORKFLOWS}  # fmt: skip
            top = max(score.values())
            picks = [w for w in WORKFLOWS if score[w] == top]
            per_model[m] = {"score": score, "picks": picks,
                            "regret": round(sum(regret(m, w) for w in picks) / len(picks), 4)}  # fmt: skip
        out["transfer"][key] = {
            "models": per_model,
            "regret_mean": round(sum(v["regret"] for v in per_model.values()) / len(models), 4)}  # fmt: skip
    out["repeat"] = repeat(spec)
    path = spec.root / "analysis" / "autofit.json"
    path.write_text(
        json.dumps(out, indent=1, sort_keys=True) + "\n", encoding="utf-8", newline="\n"
    )
    print(json.dumps({k: out[k] for k in ("regret_random_mean", "regret_fixed_mean")}, indent=1))
    print({k: v["regret_mean"] for k, v in out["probe"].items()})
    print({k: (v["regret_mean"], {m: x["picks"] for m, x in v["models"].items()})
           for k, v in out["transfer"].items()})  # fmt: skip
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
