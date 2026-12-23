"""Tables, macros and the figure of the feedback and steering experiment (docs/adr/0011).

    ~/.venvs/genstudy-analysis/bin/python scripts/steer_report.py

Reads ``studies/steer_2026/`` (sample, revisions, regraph, solve) and writes ``report.json``,
``steer_macros.tex``, ``tab_steer_repair.tex``, ``tab_steer_steering.tex``,
``tab_steer_solve.tex`` and ``fig_steer.pdf`` there. No request; deterministic. The outcomes
are those fixed in ADR-0011: repair by arm and round, harm, compliance with a steering
direction as measured on the graph, the solvability check, and the usable and clean shares of
the first drafts as the comparison for a steered revision. The checklist request (amendment of
2026-12-23) is reported as soon as all of its revisions exist. The macros of the calibration
check (``scripts/autofit_check.py``) are written here as well.
"""

from __future__ import annotations

import json
import sys
from collections import Counter, defaultdict
from math import comb, sqrt
from pathlib import Path
from statistics import median

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import steer

from genstudy.config import load_study
from genstudy.feedback import KINDS, constraint_kinds, diagnose
from genstudy.graphing import parse_reply
from genstudy.metrics import core_model
from genstudy.store import RunStore

OUT = steer.OUT
REPAIR = ("nonlinear", "other", "detached")
STRATA = {"nonlinear": "Nonlinear expression", "other": "Other failed check",
          "detached": "Usable, with detached part"}  # fmt: skip
MODELS = {"glmflash": "GLM-5.3-Flash", "deepseek": "DeepSeek-V4.1-Flash",
          "gptoss": "gpt-oss-120b", "qwen": "Qwen3.8-27B"}  # fmt: skip
ARMS = {"baseline": "Initial formulation", "generic": "Generic request",
        "checklist": "Checklist request", "feedback": "Graph feedback",
        "grow": "Steered: larger", "shrink": "Steered: smaller", "add": "Steered: add a constraint",
        "reference": "Published formulations"}  # fmt: skip
OUTCOMES = ("optimal", "infeasible", "not_expressible", "code_error")


def wilson(k: int, n: int) -> tuple[float, float]:
    if not n:
        return (0.0, 0.0)
    z = 1.959964
    p = k / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return (max(0.0, centre - half), min(1.0, centre + half))


def mcnemar(b: int, c: int) -> float:
    """Exact two-sided McNemar test on the discordant pairs."""
    n = b + c
    if not n:
        return 1.0
    tail = sum(comb(n, i) for i in range(min(b, c) + 1)) / 2**n
    return min(1.0, 2 * tail)


def holm(ps: dict[str, float]) -> dict[str, float]:
    """Holm-adjusted p values of a family of tests."""
    out, worst = {}, 0.0
    for k, key in enumerate(sorted(ps, key=ps.__getitem__)):
        worst = max(worst, min(1.0, (len(ps) - k) * ps[key]))
        out[key] = worst
    return out


def pct(k: int, n: int) -> str:
    return r"\TBD" if not n else f"{100 * k / n:.0f}\\,\\%"


def _core_kinds(rnd: dict) -> set[str]:
    """Kinds of constraints inside the core of a revision (empty when it has no core)."""
    call = rnd.get("graph_call")
    if not call or rnd.get("metrics") is None:
        return set()
    core = core_model(parse_reply(call["response"]["content"]))
    return constraint_kinds(core) if core else set()


def load(spec) -> dict:
    items = {i["id"]: i for i in steer._sample()}
    base_size = {}
    for model in steer.MODELS:
        base = steer._baseline(spec, model)
        for i in items.values():
            if i["model"] == model and base[i["id"]]["model"] is not None:
                m = base[i["id"]]["model"]
                base_size[i["id"]] = (len(m.variablesInModel), len(m.constraints))
    revs = {}
    for model in steer.MODELS:
        for r in RunStore(OUT / "revisions" / f"{model}.jsonl").records():
            revs[r["id"], r["arm"]] = r
    regraph = {r["run_id"]: r for r in RunStore(OUT / "regraph.jsonl").records()}
    solved = {(r["id"], r["arm"]): r for r in steer.sc._read_jsonl(OUT / "solve.jsonl")
              if r["final"]}  # fmt: skip
    return {"items": items, "base_size": base_size, "revs": revs, "regraph": regraph,
            "solved": solved}  # fmt: skip


def fresh(spec) -> dict:
    """First drafts of the models of the experiment: how many are usable, how many clean.

    The comparison for a steered revision: all runs of Experiments 1 and 2 of these models,
    with *clean* as in the draw of the sample (usable and no finding).
    """
    rows = json.loads((spec.root / "analysis" / "summary.json").read_text(encoding="utf-8"))["rows"]
    n = usable = clean = 0
    for model in steer.MODELS:
        base = steer._baseline(spec, model)
        for r in rows:
            if r["model"] != model:
                continue
            n += 1
            if r["stage"] != "usable":
                continue
            usable += 1
            b = base[r["run_id"]]
            clean += not diagnose(b["model"], gate_passed=b["gate_passed"])
    return {"n": n, "usable": usable, "clean": clean}


def repair_arms(d: dict) -> tuple[str, ...]:
    """The arms of the repair part; the checklist counts once every defective draft has it."""
    items = [i for i in d["items"].values() if i["stratum"] in REPAIR]
    done = bool(items) and all((i["id"], "checklist") in d["revs"] for i in items)
    return ("feedback", "checklist", "generic") if done else ("feedback", "generic")


def repair(d: dict) -> dict:
    """Outcome 1 and 2: clean and usable by arm and round, per stratum and model, per finding."""
    out: dict = {"rows": {}, "findings": {}, "paired": {}}
    arms = repair_arms(d)
    items = [i for i in d["items"].values() if i["stratum"] in REPAIR]
    complete = [i for i in items if all((i["id"], a) in d["revs"] for a in ("feedback", "generic"))]

    def cell(group: list[dict]) -> dict:
        row: dict = {"n": len(group)}
        for arm in arms:
            rs = [d["revs"][i["id"], arm] for i in group]
            row[arm] = {
                "clean_1": sum(bool(r["rounds"]) and r["rounds"][0]["clean"] for r in rs),
                "clean_2": sum(bool(r["rounds"]) and r["rounds"][-1]["clean"] for r in rs),
                "usable_1": sum(bool(r["rounds"]) and r["rounds"][0]["stage"] == "usable" for r in rs),
                "usable_2": sum(bool(r["rounds"]) and r["rounds"][-1]["stage"] == "usable" for r in rs),
                "unparsed": sum(bool(r["rounds"]) and r["rounds"][-1]["findings"] is None for r in rs),
                "second_round": sum(len(r["rounds"]) > 1 for r in rs),
            }  # fmt: skip
        return row

    for s in REPAIR:
        out["rows"][s] = cell([i for i in complete if i["stratum"] == s])
    out["rows"]["failing"] = cell([i for i in complete if i["stratum"] != "detached"])
    out["rows"]["all"] = cell(complete)
    for m in MODELS:
        out["rows"][m] = cell([i for i in complete if i["model"] == m])
    for key, pick in (("clean", lambda r: r["rounds"][-1]["clean"]),
                      ("clean_1", lambda r: r["rounds"][0]["clean"]),
                      ("usable", lambda r: r["rounds"][-1]["stage"] == "usable")):  # fmt: skip
        pairs = Counter(
            (bool(d["revs"][i["id"], "feedback"]["rounds"] and pick(d["revs"][i["id"], "feedback"])),
             bool(d["revs"][i["id"], "generic"]["rounds"] and pick(d["revs"][i["id"], "generic"])))
            for i in complete)  # fmt: skip
        b, c = pairs[True, False], pairs[False, True]
        out["paired"][key] = {"feedback_only": b, "generic_only": c, "both": pairs[True, True],
                              "neither": pairs[False, False], "p": round(mcnemar(b, c), 4)}  # fmt: skip
    if "checklist" in arms:
        # The two questions of the amendment: what the diagnosis adds to the explanations
        # (feedback against checklist) and what the explanations add to a bare request.
        def ok(item: dict, arm: str) -> bool:
            rounds = d["revs"][item["id"], arm]["rounds"]
            return bool(rounds and rounds[-1]["clean"])

        contrasts = {}
        for a, b in (("feedback", "checklist"), ("checklist", "generic")):
            pairs = Counter((ok(i, a), ok(i, b)) for i in complete)
            contrasts[f"{a}_vs_{b}"] = {
                f"{a}_only": pairs[True, False], f"{b}_only": pairs[False, True],
                "both": pairs[True, True], "neither": pairs[False, False],
                "p": round(mcnemar(pairs[True, False], pairs[False, True]), 4)}  # fmt: skip
        for key, p in holm({k: x["p"] for k, x in contrasts.items()}).items():
            contrasts[key]["p_holm"] = round(p, 4)
        out["paired_checklist"] = contrasts
    for code in ("nonlinear", "objective_count", "no_integer", "detached", "unused", "no_core",
                 "no_formulation"):  # fmt: skip
        with_code = [i for i in complete if code in i["findings"]]
        row = {"n": len(with_code)}
        for arm in arms:
            row[arm] = sum(
                (last := d["revs"][i["id"], arm]["rounds"][-1])["findings"] is not None
                and code not in [f["code"] for f in last["findings"]]
                for i in with_code if d["revs"][i["id"], arm]["rounds"])  # fmt: skip
        out["findings"][code] = row
    # Collateral change: constraint families after the final revision against the draft.
    for arm in arms:
        deltas = [d["revs"][i["id"], arm]["rounds"][-1]["metrics"]["n_constraints"]
                  - d["base_size"][i["id"]][1]
                  for i in complete if i["id"] in d["base_size"] and d["revs"][i["id"], arm]["rounds"]
                  and d["revs"][i["id"], arm]["rounds"][-1]["metrics"]]  # fmt: skip
        out[f"delta_constraints_{arm}"] = {"n": len(deltas),
                                           "median": median(deltas) if deltas else None,
                                           "unchanged": sum(x == 0 for x in deltas)}  # fmt: skip
    out["n_sampled"], out["n_complete"] = len(items), len(complete)
    return out


def steering(d: dict) -> dict:
    """Outcomes 3 and 4: harm and compliance on the clean drafts, per arm."""
    out: dict = {"arms": {}, "deltas": {}}
    items = [i for i in d["items"].values() if i["stratum"] == "clean"]
    for arm in ("generic", "grow", "shrink", "add"):
        rs = [(i, d["revs"][i["id"], arm]) for i in items
              if (i["id"], arm) in d["revs"] and d["revs"][i["id"], arm]["rounds"]]  # fmt: skip
        last = [(i, r["rounds"][-1]) for i, r in rs]
        parsed = [(i, x) for i, x in last if x["metrics"]]
        dc = [x["metrics"]["n_constraints"] - d["base_size"][i["id"]][1] for i, x in parsed]
        dv = [x["metrics"]["n_variables"] - d["base_size"][i["id"]][0] for i, x in parsed]
        out["deltas"][arm] = dc
        row = {
            "n": len(last), "parsed": len(parsed),
            "clean": sum(x["clean"] for _, x in last),
            "usable": sum(x["stage"] == "usable" for _, x in last),
            "stages": dict(Counter(x["stage"] for _, x in last)),
            "more_constraints": sum(x > 0 for x in dc), "fewer_constraints": sum(x < 0 for x in dc),
            # a change larger than the parser's own variation (retest: within two families)
            "more_beyond": sum(x > 2 for x in dc), "fewer_beyond": sum(x < -2 for x in dc),
            "median_delta_constraints": median(dc) if dc else None,
            "median_delta_variables": median(dv) if dv else None,
            "median_before": median(d["base_size"][i["id"]][1] for i, _ in parsed) if parsed else None,
            "median_after": median(x["metrics"]["n_constraints"] for _, x in parsed) if parsed else None,
        }  # fmt: skip
        if arm in ("add", "generic"):
            # the kind drawn for the draft: present in the core after the revision?
            asked = [(i, x) for i, x in last if i.get("kind")]
            row["kind_n"] = len(asked)
            row["kind_present"] = sum(i["kind"] in _core_kinds(x) for i, x in asked)
            row["kind_present_usable"] = sum(
                i["kind"] in _core_kinds(x) and x["stage"] == "usable" for i, x in asked)  # fmt: skip
            row["kinds"] = dict(Counter(i["kind"] for i, _ in asked))
        if arm == "grow":
            row["complied_usable"] = sum(
                x["metrics"]["n_constraints"] > d["base_size"][i["id"]][1] and x["stage"] == "usable"
                for i, x in parsed)  # fmt: skip
        if arm == "shrink":
            row["complied_usable"] = sum(
                x["metrics"]["n_constraints"] < d["base_size"][i["id"]][1] and x["stage"] == "usable"
                for i, x in parsed)  # fmt: skip
        out["arms"][arm] = row
    out["n_sampled"] = len(items)
    out["add_skipped"] = sum(i.get("kind") is None for i in items)
    return out


def retest(d: dict) -> dict:
    """The parser's agreement with itself on the baseline drafts (stage, clean, size)."""
    rows = [(d["items"][k], r) for k, r in d["regraph"].items() if k in d["items"]]
    sized = [(i, r) for i, r in rows if r["metrics"] and i["id"] in d["base_size"]]
    dc = [r["metrics"]["n_constraints"] - d["base_size"][i["id"]][1] for i, r in sized]
    dv = [r["metrics"]["n_variables"] - d["base_size"][i["id"]][0] for i, r in sized]
    return {
        "n": len(rows),
        "same_stage": sum(i["stage"] == r["stage"] for i, r in rows),
        "same_clean": sum((i["stratum"] == "clean") == bool(r["clean"]) for i, r in rows),
        "changes": dict(Counter(f"{i['stage']}>{r['stage']}" for i, r in rows
                                if i["stage"] != r["stage"])),
        "usable": sum(i["stage"] == "usable" for i, r in rows),
        "usable_lost": sum(i["stage"] == "usable" and r["stage"] != "usable" for i, r in rows),
        # the control for the repair: a defect that is gone when the same text is only parsed again
        "defective": sum(i["stratum"] != "clean" for i, _ in rows),
        "clean_by_reparsing": sum(i["stratum"] != "clean" and bool(r["clean"]) for i, r in rows),
        "within_two": sum(abs(x) <= 2 for x in dc),
        "sized": len(sized),
        "same_constraints": sum(x == 0 for x in dc), "same_variables": sum(x == 0 for x in dv),
        "max_abs_delta_constraints": max((abs(x) for x in dc), default=None),
        "delta_constraints": dc,
    }  # fmt: skip


def _error_name(stderr: str | None) -> str:
    """The exception a script ended with; a KeyError is an index missing in the invented data."""
    lines = (stderr or "").strip().splitlines()
    return lines[-1].split(":")[0].split(".")[-1].strip() if lines else "none"


def solving(d: dict) -> dict:
    """Outcome 5: the solvability check per group of texts and arm, and paired by draft."""
    out: dict = {"groups": {}, "paired": {}}
    by_group: dict[tuple[str, str], Counter] = defaultdict(Counter)
    errors: Counter = Counter()
    for (item_id, arm), r in d["solved"].items():
        if arm == "reference":
            group = "reference"
        else:
            group = "clean" if d["items"][item_id]["stratum"] == "clean" else "repair"
            if d["items"][item_id]["stratum"] in ("nonlinear", "other"):
                by_group["failing", arm][r["result"]["outcome"]] += 1
        by_group[group, arm][r["result"]["outcome"]] += 1
        if r["result"]["outcome"] == "code_error":
            errors[_error_name(r["result"].get("stderr_tail"))] += 1
    for (group, arm), c in sorted(by_group.items()):
        out["groups"][f"{group}|{arm}"] = {"n": sum(c.values()), **dict(c)}
    out["code_errors"] = dict(errors.most_common())
    for group, arms in (("repair", repair_arms(d)),
                        ("clean", ("generic", "grow", "shrink", "add"))):  # fmt: skip
        for arm in arms:
            ids = [i for i, x in d["items"].items()
                   if ("clean" if x["stratum"] == "clean" else "repair") == group
                   and (i, "baseline") in d["solved"] and (i, arm) in d["solved"]]  # fmt: skip
            pairs = Counter((d["solved"][i, "baseline"]["result"]["outcome"] == "optimal",
                             d["solved"][i, arm]["result"]["outcome"] == "optimal") for i in ids)  # fmt: skip
            b, c = pairs[False, True], pairs[True, False]
            out["paired"][f"{group}|{arm}"] = {"n": len(ids), "gained": b, "lost": c,
                                               "p": round(mcnemar(b, c), 4)}  # fmt: skip
    ids = [i for i, x in d["items"].items() if x["stratum"] != "clean"
           and (i, "feedback") in d["solved"] and (i, "generic") in d["solved"]]  # fmt: skip
    pairs = Counter((d["solved"][i, "feedback"]["result"]["outcome"] == "optimal",
                     d["solved"][i, "generic"]["result"]["outcome"] == "optimal") for i in ids)  # fmt: skip
    out["paired"]["feedback_vs_generic"] = {
        "n": len(ids), "feedback_only": pairs[True, False], "generic_only": pairs[False, True],
        "p": round(mcnemar(pairs[True, False], pairs[False, True]), 4)}  # fmt: skip
    return out


def _n(x: int | float | None) -> str:
    if x is None:
        return r"\TBD"
    if isinstance(x, float) and not x.is_integer():
        return f"{x:.1f}"
    return f"{int(x):,}".replace(",", "{,}")


def _p(p: float) -> str:
    return "$p<0.001$" if p < 0.001 else f"$p={p:.3f}$"


def macros(rep: dict, autofit: dict | None) -> dict[str, str]:
    r, s, t, v = rep["repair"], rep["steering"], rep["retest"], rep["solving"]
    m: dict[str, str] = {}
    allr, fail, det = r["rows"]["all"], r["rows"]["failing"], r["rows"]["detached"]
    m["fbDrafts"] = _n(r["n_complete"] + s["n_sampled"])
    m["fbRepairDrafts"] = _n(allr["n"])
    m["fbFailingDrafts"] = _n(fail["n"])
    m["fbNonlinearDrafts"] = _n(r["rows"]["nonlinear"]["n"])
    m["fbOtherDrafts"] = _n(r["rows"]["other"]["n"])
    m["fbDetachedDrafts"] = _n(det["n"])
    m["fbCleanDrafts"] = _n(s["n_sampled"])
    f0 = rep["fresh"]
    m["srFreshN"], m["srFreshUsable"], m["srFreshClean"] = (
        _n(f0["n"]), pct(f0["usable"], f0["n"]), pct(f0["clean"], f0["n"]))  # fmt: skip
    for arm, tag in (("feedback", "Graph"), ("checklist", "Checklist"), ("generic", "Generic")):
        if arm not in allr:
            continue
        a, f = allr[arm], fail[arm]
        m[f"fbCleanOne{tag}"] = pct(a["clean_1"], allr["n"])
        m[f"fbCleanTwo{tag}"] = pct(a["clean_2"], allr["n"])
        m[f"fbCleanTwo{tag}N"] = _n(a["clean_2"])
        lo, hi = wilson(a["clean_2"], allr["n"])
        m[f"fbNotCleanTwo{tag}"] = _n(allr["n"] - a["clean_2"])
        m[f"fbCleanTwo{tag}CI"] = f"{100 * lo:.0f} to {100 * hi:.0f}\\,\\%"
        m[f"fbUsableOne{tag}"] = pct(f["usable_1"], fail["n"])
        m[f"fbUsableTwo{tag}"] = pct(f["usable_2"], fail["n"])
        m[f"fbUsableTwo{tag}N"] = _n(f["usable_2"])
        m[f"fbSecondRound{tag}"] = _n(a["second_round"])
        m[f"fbUnparsed{tag}"] = _n(a["unparsed"])
        m[f"fbDetachedClean{tag}"] = _n(det[arm]["clean_2"])
        m[f"fbNonlinearResolved{tag}"] = _n(r["findings"]["nonlinear"][arm])
        m[f"fbDetachedResolved{tag}"] = _n(r["findings"]["detached"][arm])
        d = r[f"delta_constraints_{arm}"]
        m[f"fbUnchangedSize{tag}"] = pct(d["unchanged"], d["n"])
    m["fbNonlinearFindings"] = _n(r["findings"]["nonlinear"]["n"])
    m["fbDetachedFindings"] = _n(r["findings"]["detached"]["n"])
    m["fbCleanTest"] = _p(r["paired"]["clean"]["p"])
    m["fbCleanOneTest"] = _p(r["paired"]["clean_1"]["p"])
    m["fbUsableTest"] = _p(r["paired"]["usable"]["p"])
    if "paired_checklist" in r:
        x, y = (r["paired_checklist"][k] for k in ("feedback_vs_checklist", "checklist_vs_generic"))
        m["fbDiagnosisTest"], m["fbExplanationTest"] = _p(x["p_holm"]), _p(y["p_holm"])
        m["fbDiagnosisGraphOnly"] = _n(x["feedback_only"])
        m["fbDiagnosisChecklistOnly"] = _n(x["checklist_only"])
        m["fbExplanationChecklistOnly"] = _n(y["checklist_only"])
        m["fbExplanationGenericOnly"] = _n(y["generic_only"])
    m["fbGraphOnly"] = _n(r["paired"]["clean"]["feedback_only"])
    m["fbGenericOnly"] = _n(r["paired"]["clean"]["generic_only"])
    for arm, tag in (
        ("generic", "Generic"),
        ("grow", "Grow"),
        ("shrink", "Shrink"),
        ("add", "Add"),
    ):
        a = s["arms"].get(arm)
        if not a:
            continue
        m[f"sr{tag}N"] = _n(a["n"])
        m[f"sr{tag}Usable"] = _n(a["usable"])
        m[f"sr{tag}Clean"] = _n(a["clean"])
        m[f"sr{tag}NotClean"] = _n(a["n"] - a["clean"])
        m[f"sr{tag}NotUsable"] = _n(a["n"] - a["usable"])
        m[f"sr{tag}More"] = _n(a["more_constraints"])
        m[f"sr{tag}Fewer"] = _n(a["fewer_constraints"])
        m[f"sr{tag}MoreBeyond"] = _n(a["more_beyond"])
        m[f"sr{tag}FewerBeyond"] = _n(a["fewer_beyond"])
        m[f"sr{tag}MedianDelta"] = _n(a["median_delta_constraints"])
        m[f"sr{tag}Before"] = _n(a["median_before"])
        m[f"sr{tag}After"] = _n(a["median_after"])
        if "kind_n" in a:
            m[f"sr{tag}KindN"] = _n(a["kind_n"])
            m[f"sr{tag}KindPresent"] = _n(a["kind_present"])
            m[f"sr{tag}KindUsable"] = _n(a["kind_present_usable"])
        if "complied_usable" in a:
            m[f"sr{tag}Complied"] = _n(a["complied_usable"])
        m[f"sr{tag}Nonlinear"] = _n(a["stages"].get("nonlinear", 0))
        m[f"sr{tag}Unparsed"] = _n(a["stages"].get("unparsed", 0))
    m["srAddSkipped"] = _n(s["add_skipped"])
    m["rtDrafts"] = _n(t["n"])
    m["rtSameStage"] = _n(t["same_stage"])
    m["rtSameClean"] = _n(t["same_clean"])
    m["rtSized"] = _n(t["sized"])
    m["rtSameConstraints"] = _n(t["same_constraints"])
    m["rtSameConstraintsShare"] = pct(t["same_constraints"], t["sized"])
    m["rtUsable"] = _n(t["usable"])
    m["rtUsableLost"] = _n(t["usable_lost"])
    m["rtCleanByReparsing"] = _n(t["clean_by_reparsing"])
    m["rtWithinTwo"] = _n(t["within_two"])
    m["rtMaxDelta"] = _n(t["max_abs_delta_constraints"])
    for key, tag in (("failing|baseline", "FailingDraft"), ("failing|feedback", "FailingGraph"),
                     ("failing|generic", "FailingGeneric"), ("repair|baseline", "RepairDraft"),
                     ("repair|feedback", "RepairGraph"), ("repair|generic", "RepairGeneric"),
                     ("repair|checklist", "RepairChecklist"), ("clean|baseline", "CleanDraft"), ("clean|generic", "CleanGeneric"),
                     ("clean|grow", "CleanGrow"), ("clean|shrink", "CleanShrink"),
                     ("clean|add", "CleanAdd"), ("reference|reference", "Reference")):  # fmt: skip
        g = v["groups"].get(key)
        if g:
            m[f"sv{tag}N"] = _n(g["n"])
            m[f"sv{tag}Optimal"] = _n(g.get("optimal", 0))
            m[f"sv{tag}OptimalShare"] = pct(g.get("optimal", 0), g["n"])
            m[f"sv{tag}NotExpressible"] = _n(g.get("not_expressible", 0))
            m[f"sv{tag}Infeasible"] = _n(g.get("infeasible", 0))
            m[f"sv{tag}CodeError"] = _n(g.get("code_error", 0))
    for key, tag in (("repair|feedback", "RepairGraph"), ("repair|generic", "RepairGeneric"),
                     ("repair|checklist", "RepairChecklist"),
                     ("clean|generic", "CleanGeneric"), ("clean|grow", "CleanGrow"),
                     ("clean|shrink", "CleanShrink"), ("clean|add", "CleanAdd")):  # fmt: skip
        p = v["paired"].get(key)
        if p and p["n"]:
            m[f"sv{tag}Gained"], m[f"sv{tag}Lost"] = _n(p["gained"]), _n(p["lost"])
            m[f"sv{tag}Test"] = _p(p["p"])
    m["svGraphVsGenericTest"] = _p(v["paired"]["feedback_vs_generic"]["p"])
    m["svTexts"] = _n(sum(g["n"] for k, g in v["groups"].items() if not k.startswith("failing")))
    top = [g for k, g in v["groups"].items() if not k.startswith("failing")]
    m["svCodeErrors"] = _n(sum(v["code_errors"].values()))
    m["svKeyErrors"] = _n(v["code_errors"].get("KeyError", 0))
    m["svCodeErrorShare"] = pct(sum(g.get("code_error", 0) for g in top), sum(g["n"] for g in top))
    if autofit:
        pts = lambda x: f"{100 * x:.0f}"  # noqa: E731
        rp = autofit["repeat"]
        m["afRepeatZS"] = pts(rp["ZS"]["usable_in_two"]) + r"\,\%"
        m["afSecondsZS"] = pts(rp["ZS"]["median_wall_s"] / 100)
        m["afSecondsPS"] = pts(rp["PS"]["median_wall_s"] / 100)
        m["afRandom"] = pts(autofit["regret_random_mean"])
        m["afFixedPS"] = pts(autofit["regret_fixed_mean"]["PS"])
        m["afProbeFive"] = pts(autofit["probe"]["5"]["regret_mean"])
        m["afProbeFiveRuns"] = str(autofit["probe"]["5"]["runs"])
        m["afProbeTen"] = pts(autofit["probe"]["10"]["regret_mean"])
        m["afProbeTenRuns"] = str(autofit["probe"]["10"]["runs"])
        m["afTransferVerdict"] = pts(autofit["transfer"]["accepted_frozen"]["regret_mean"])
        m["afTransferObjective"] = pts(autofit["transfer"]["ok_original"]["regret_mean"])
    return m


def tables(rep: dict) -> dict[str, str]:
    r, s, v = rep["repair"], rep["steering"], rep["solving"]
    head = "%% Generated by scripts/steer_report.py; do not edit.\n"
    shown = [a for a in ("feedback", "checklist", "generic") if a in r["rows"]["all"]]
    heads = " & ".join(rf"\multicolumn{{3}}{{c}}{{{ARMS[a]}}}" for a in shown)
    rules = "".join(rf"\cmidrule({'l' if k == len(shown) - 1 else 'lr'}){{{3 * k + 3}-{3 * k + 5}}}"
                    for k in range(len(shown)))  # fmt: skip
    lines = [head + rf"\begin{{tabular}}{{@{{}}lr{'rrr' * len(shown)}@{{}}}}", r"\toprule",
             rf" & & {heads} \\", rules,
             " & Number" + " & 1 round & 2 rounds & usable" * len(shown) + r" \\",
             r"\midrule"]  # fmt: skip

    def row(label: str, key: str) -> str:
        x = r["rows"][key]
        cells = [str(x["n"])]
        for arm in shown:
            cells += [str(x[arm]["clean_1"]), str(x[arm]["clean_2"]), str(x[arm]["usable_2"])]
        return f"{label} & " + " & ".join(cells) + r" \\"

    lines += [row(label, key) for key, label in STRATA.items()]
    lines += [r"\midrule"] + [row(label, key) for key, label in MODELS.items()]
    lines += [
        r"\midrule",
        row("All defective formulations", "all"),
        r"\bottomrule",
        r"\end{tabular}",
    ]
    out = {"tab_steer_repair.tex": "\n".join(lines) + "\n"}

    lines = [head + r"\begin{tabular}{@{}lrrrrrrr@{}}", r"\toprule",
             r" & & & & \multicolumn{4}{c}{Constraint families} \\", r"\cmidrule(l){5-8}",
             r"Request & Number & Usable & Defect-free & median before & median after & more & fewer \\",
             r"\midrule"]  # fmt: skip
    for arm in ("generic", "grow", "shrink", "add"):
        a = s["arms"].get(arm)
        if a:
            lines.append(f"{ARMS[arm]} & {a['n']} & {a['usable']} & {a['clean']} & "
                         f"{_n(a['median_before'])} & {_n(a['median_after'])} & "
                         f"{a['more_constraints']} & {a['fewer_constraints']} \\\\")  # fmt: skip
    lines += [r"\bottomrule", r"\end{tabular}"]
    out["tab_steer_steering.tex"] = "\n".join(lines) + "\n"

    lines = [head + r"\begin{tabular}{@{}llrrrrrr@{}}", r"\toprule",
             r"Formulation & Version & Number & Optimal & Infeasible & Not expressible & Code error & Other \\",
             r"\midrule"]  # fmt: skip
    blocks = (("Defective", "repair", ("baseline", "generic", "checklist", "feedback")),
              ("Defect-free", "clean", ("baseline", "generic", "grow", "shrink", "add")),
              ("Reference", "reference", ("reference",)))  # fmt: skip
    for b, (label, group, arms) in enumerate(blocks):
        if b:
            lines.append(r"\midrule")
        for k, arm in enumerate(arms):
            g = v["groups"].get(f"{group}|{arm}")
            if not g:
                continue
            other = g["n"] - sum(g.get(o, 0) for o in OUTCOMES)
            name = "Published formulation" if arm == "reference" else ARMS[arm]
            lines.append(f"{label if k == 0 else ''} & {name} & {g['n']} & "
                         + " & ".join(str(g.get(o, 0)) for o in OUTCOMES) + f" & {other} \\\\")  # fmt: skip
    lines += [r"\bottomrule", r"\end{tabular}"]
    out["tab_steer_solve.tex"] = "\n".join(lines) + "\n"
    return out


def _tex(text: str) -> str:
    for a, b in (("&", r"\&"), ("%", r"\%"), ("_", r"\_"), ("#", r"\#")):
        text = text.replace(a, b)
    return text


def requests_table(checklist: bool) -> str:
    """The request texts of the experiment, verbatim from ``genstudy.feedback``."""
    from genstudy import feedback as fb
    from genstudy.graphing import Constraint, Model, ObjectiveFunction, Variable

    # A stand-in graph, so that the size sentence shows its two numbers as n and m.
    v = Variable(Number=1, Abbreviation="x", Name="x", Description="", Domain="binary")
    o = ObjectiveFunction(Name="o", Number=0, equation="", description="", VariablesIncluded=[1],
                          Linear=True)  # fmt: skip
    c = Constraint(Name="c", Number=1, equation="", description="", VariablesIncluded=[1],
                   Linear=True)  # fmt: skip
    m = Model(ContainsFormulation=True, variablesInModel=[v], objective_functions=[o],
              constraints=[c])  # fmt: skip

    def sized(text: str) -> str:
        return text.replace("has 1 families of decision variables and 1 families",
                            "has $n$ families of decision variables and $m$ families")  # fmt: skip

    rows = [
        ("Generic request", fb.GENERIC_MESSAGE),
        *([("Checklist request", fb.CHECKLIST_MESSAGE)] if checklist else []),
        ("Feedback request", f"{fb.FEEDBACK_HEAD} [numbered list of the defects, Table~\\ref{{tab:findings}}] "
                             f"{fb.FEEDBACK_TAIL}{fb.RETURN}"),
        ("Defect: nonlinear expressions",
         fb._finding_text(fb.Finding("nonlinear", ("[name: expression]",), 1)).replace("\n", " ")),
        ("Defect: detached part",
         fb._finding_text(fb.Finding("detached", ("[name: expression]",), 1)).replace("\n", " ")),
        ("Steering: larger", sized(fb.steering_message("grow", m))),
        ("Steering: smaller", sized(fb.steering_message("shrink", m))),
        ("Steering: add a constraint", fb.steering_message("add", m, "headway")),
    ]  # fmt: skip
    kinds = "; ".join(f"{k}: {text}" for k, (_, text) in fb.KINDS.items())
    lines = ["%% Generated by scripts/steer_report.py; do not edit.",
             r"\begin{tabular}{@{}p{0.2\textwidth}p{0.76\textwidth}@{}}", r"\toprule",
             r"Request & Text \\", r"\midrule"]  # fmt: skip
    for label, text in rows:
        body = _tex(" ".join(text.split())).replace(
            r"Table~\ref{tab:findings}", r"Table~\ref{tab:findings}"
        )
        lines.append(f"{label} & \\textit{{{body}}} \\\\")
    lines.append(f"Constraints that can be added & \\textit{{{_tex(kinds)}}} \\\\")
    lines += [r"\bottomrule", r"\end{tabular}"]
    return "\n".join(lines) + "\n"


def figure(rep: dict) -> None:
    import figstyle as fs
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fs.apply()
    r, s, t, v = rep["repair"], rep["steering"], rep["retest"], rep["solving"]
    fig, (ax1, ax2, ax3) = plt.subplots(1, 3, figsize=(fs.WIDTH, 2.45),
                                        gridspec_kw={"width_ratios": [1.0, 1.05, 1.25]})  # fmt: skip
    # A: clean after one and two rounds, per stratum and arm
    keys = [*STRATA]
    labels = ["nonlinear", "other", "detached"]
    bars = [b for b in (("feedback", fs.TUERKIS, fs.LIGHTTUERKIS, "graph feedback"),
                        ("checklist", fs.MIDBLUE, fs.LIGHTBLUE, "checklist"),
                        ("generic", fs.GREY, fs.LIGHTGREY, "generic"))
            if b[0] in r["rows"]["all"]]  # fmt: skip
    w = 0.72 / len(bars)
    for j, (arm, colour, light, _) in enumerate(bars):
        for k, key in enumerate(keys):
            row = r["rows"][key]
            n = max(row["n"], 1)
            one, two = row[arm]["clean_1"] / n, row[arm]["clean_2"] / n
            x = k + (j - (len(bars) - 1) / 2) * w
            ax1.bar(x, one, w * 0.92, color=colour, label=None)
            ax1.bar(x, two - one, w * 0.92, bottom=one, color=light)
            ax1.text(
                x, two + 0.02, f"{row[arm]['clean_2']}", ha="center", va="bottom", fontsize=6.5
            )
    ax1.set_xticks(
        range(len(keys)),
        [f"{a}\n($n={r['rows'][k]['n']}$)" for a, k in zip(labels, keys, strict=False)],
    )
    ax1.set_ylim(0, 1.12)
    ax1.set_yticks([0, 0.5, 1.0], ["0", "50", "100"])
    ax1.set_ylabel(r"Defect-free MILPs (\%)")
    ax1.set_title("A  Repair")
    handles = [plt.Rectangle((0, 0), 1, 1, color=b[1]) for b in bars]
    ax1.legend(handles, [b[3] for b in bars], loc="upper center",
               bbox_to_anchor=(0.5, -0.3), ncol=2, handlelength=1, columnspacing=1.0,
               borderaxespad=0.1, handletextpad=0.4)  # fmt: skip
    # B: change of constraint families per request, against the parser's own noise
    arms = ("generic", "grow", "shrink", "add")
    names = ["generic", "larger", "smaller", "add a\nconstraint"]
    colours = (fs.GREY, fs.MIDBLUE, fs.VIOLETT, fs.DUNKELBLAU)
    noise = sorted(t["delta_constraints"])
    if noise:
        lo, hi = noise[int(0.05 * (len(noise) - 1))], noise[round(0.95 * (len(noise) - 1))]
        ax2.axhspan(lo - 0.5, hi + 0.5, color=fs.LIGHTGREY, lw=0, zorder=0)
    ax2.axhline(0, color=fs.GREY, lw=0.6, zorder=1)
    for k, (arm, colour) in enumerate(zip(arms, colours, strict=False)):
        ys = sorted(s["deltas"].get(arm, []))
        counts = Counter(ys)
        seen: Counter = Counter()
        for y in ys:
            off = (seen[y] - (counts[y] - 1) / 2) * 0.07
            seen[y] += 1
            ax2.plot(k + off, y, "o", ms=2.6, color=colour, mec="white", mew=0.3, zorder=3)
        if ys:
            ax2.plot([k - 0.3, k + 0.3], [median(ys)] * 2, color=colour, lw=1.6, zorder=2)
    ax2.set_xticks(range(len(arms)), names)
    ax2.set_xlim(-0.6, len(arms) - 0.4)
    ax2.set_ylabel("Change in constraint families")
    ax2.set_title("B  Steering")
    # C: solvability check
    defective = [("repair|baseline", "initial"), ("repair|generic", "generic"),
                 ("repair|checklist", "checklist"), ("repair|feedback", "graph feedback")]  # fmt: skip
    defective = [g for g in defective if g[0] in v["groups"]]
    clean = [("clean|baseline", "initial"), ("clean|generic", "generic"), ("clean|grow", "larger"),
             ("clean|shrink", "smaller"), ("clean|add", "add")]  # fmt: skip
    groups = defective + clean
    palette = {"optimal": fs.TUERKIS, "infeasible": fs.ORANGE, "not_expressible": fs.ROT,
               "code_error": fs.MIDGREY, "other": fs.LIGHTGREY}  # fmt: skip
    ypos = [*range(len(defective)), *(len(defective) + 0.6 + k for k in range(len(clean)))]
    for y, (key, _) in zip(ypos, groups, strict=False):
        g = v["groups"].get(key)
        if not g:
            continue
        left = 0.0
        shares = {o: g.get(o, 0) / g["n"] for o in OUTCOMES}
        shares["other"] = 1 - sum(shares.values())
        for o, share in shares.items():
            ax3.barh(y, share, 0.72, left=left, color=palette[o])
            left += share
        ax3.text(-0.02, y, "", ha="right")
    ax3.set_yticks(ypos, [name for _, name in groups])
    ax3.invert_yaxis()
    ax3.set_xlim(0, 1)
    ax3.set_xticks([0, 0.5, 1.0], ["0", "50", "100"])
    ax3.set_xlabel(r"MILPs (\%)")
    ax3.set_title("C  Solving")
    ax3.text(
        1.03,
        (len(defective) - 1) / 2,
        "defec-\ntive",
        va="center",
        fontsize=6.5,
        transform=ax3.get_yaxis_transform(),
    )
    ax3.text(
        1.03,
        len(defective) + 2.6,
        "defect-\nfree",
        va="center",
        fontsize=6.5,
        transform=ax3.get_yaxis_transform(),
    )
    handles = [plt.Rectangle((0, 0), 1, 1, color=palette[o]) for o in palette]
    ax3.legend(handles, ["optimal", "infeasible", "not expressible", "code error", "other"],
               loc="upper center", bbox_to_anchor=(0.45, -0.2), ncol=3, handlelength=1,
               columnspacing=0.9, handletextpad=0.4)  # fmt: skip
    for ax in (ax1, ax2, ax3):
        ax.spines[["top", "right"]].set_visible(False)
    fig.subplots_adjust(left=0.065, right=0.945, top=0.9, bottom=0.26, wspace=0.42)
    fs.save(fig, OUT / "fig_steer")
    plt.close(fig)


def main() -> int:
    spec = load_study(steer.REPO / steer.STUDY)
    d = load(spec)
    rep = {"repair": repair(d), "steering": steering(d), "retest": retest(d),
           "solving": solving(d), "fresh": fresh(spec), "kinds": sorted(KINDS)}  # fmt: skip
    steer._write_json(OUT / "report.json", rep)
    path = spec.root / "analysis" / "autofit.json"
    autofit = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None
    body = "%% Generated by scripts/steer_report.py; do not edit.\n" + "".join(
        f"\\newcommand{{\\{k}}}{{{val}}}\n" for k, val in sorted(macros(rep, autofit).items()))  # fmt: skip
    (OUT / "steer_macros.tex").write_text(body, encoding="utf-8", newline="\n")
    (OUT / "tab_steer_requests.tex").write_text(
        requests_table("checklist" in repair_arms(d)), encoding="utf-8", newline="\n"
    )
    for name, text in tables(rep).items():
        (OUT / name).write_text(text, encoding="utf-8", newline="\n")
    if "--no-figure" not in sys.argv:
        figure(rep)
    print(json.dumps({k: rep[k] for k in ("repair", "solving")}, indent=1)[:3000])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
