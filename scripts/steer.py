"""Graph feedback and steering on a subset of the study's drafts (docs/adr/0011).

    set -a; . ~/.config/raiLP/secrets.env; set +a
    python3 scripts/steer.py draw              # the subset (seeded, stratified)
    python3 scripts/steer.py regraph           # parse the baseline drafts again (test-retest)
    python3 scripts/steer.py revise <model>    # the arms of one model: revise, graph, repeat
    python3 scripts/steer.py solve             # baseline and revised texts -> PuLP -> CBC
    python3 scripts/steer.py report            # scripts/steer_report.py

The main study stops at the verdict: a draft is usable or it is not. Here the graph answers
the draft's author. A draft with findings (``genstudy.feedback.diagnose``) is revised by the
model that wrote it, once with the findings (arm ``feedback``) and once with a request to
revise that carries no finding (arm ``generic``, the control: a second attempt alone). Each
revision is parsed and checked like a first answer, and a second round follows while findings
remain. The arm ``checklist`` (2026-12-23) explains every check and its remedy without saying
which one failed, and separates the diagnosis from the instruction. A clean draft is steered instead: towards a larger model (``grow``), a smaller one
(``shrink``) and one with a kind of railway constraint its graph does not contain (``add``),
and it also gets the generic request, which measures what a revision without a reason costs.

Every revision is one request to the generating model: the study's general system prompt,
the opening message with the paper's introduction, the draft as the model's answer and the
request. The drafts of all four workflows are revised in this one form. Generators and
parser are served by ScaDS; one process, the pacing of the study.

The solve step repeats the study's solvability check (``scripts/solve_check.py``, the same
prompts; the translator is Codestral, since Devstral 2 is no longer offered) on the baseline
drafts, on the final text of every arm and on the six published formulations.
"""

from __future__ import annotations

import hashlib
import json
import os
import random
import sys
from collections import Counter
from dataclasses import asdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import solve_check as sc

from genstudy import prompts
from genstudy.analyze import yield_stage
from genstudy.config import PacingSpec, load_study
from genstudy.feedback import (
    CHECKLIST_MESSAGE,
    FEEDBACK_VERSION,
    GENERIC_MESSAGE,
    KINDS,
    constraint_kinds,
    diagnose,
    feedback_message,
    steering_message,
)
from genstudy.graphing import Model, graph_answer, grapher_fingerprint, parse_reply
from genstudy.llm import ChatClient, EndpointError
from genstudy.metrics import core_metrics, graph_metrics
from genstudy.notation import notation
from genstudy.runner import harness_provenance
from genstudy.store import RunStore

REPO = Path(__file__).resolve().parent.parent
STUDY = "studies/paper0_2026/study.toml"
OUT = REPO / "studies" / "steer_2026"
SEED = 20261212
TEMPERATURE = 0.6
MAX_TOKENS = 16000
MAX_ROUNDS = 2
#: Drafts per model and stratum. ``other`` takes what there is of the rare stages.
PER_MODEL = {"nonlinear": 10, "other": 3, "detached": 4, "clean": 10}
OTHER_STAGES = ("objective_count", "no_integer", "no_core", "no_formulation")
ARMS = {
    "repair": ("feedback", "generic", "checklist"),
    "clean": ("generic", "grow", "shrink", "add"),
}
#: The generators as ScaDS serves them on 2026-12-12, each reasoning as little as it allows
#: (ADR-0003). gpt-oss and Qwen were served by DeepInfra in the main study (ADR-0004), with the
#: same settings in OpenRouter's notation. MiniMax-M3 is no longer served anywhere we may use,
#: so its drafts are not revised.
MODELS: dict[str, dict] = {
    "glmflash": {"served_id": "zai-org/GLM-5.3-Flash", "extra": {"reasoning_effort": "low"}},
    "deepseek": {"served_id": "deepseek-ai/DeepSeek-V4.1-Flash",
                 "extra": {"chat_template_kwargs": {"thinking": False}}},
    "gptoss": {"served_id": "openai/gpt-oss-120b", "extra": {"reasoning_effort": "low"}},
    "qwen": {"served_id": "Qwen/Qwen3.8-27B",
             "extra": {"chat_template_kwargs": {"enable_thinking": False}}},
}  # fmt: skip
#: Devstral 2, the translator of the solvability check of 2026-10-07, is no longer offered;
#: Codestral is its vendor's current code model and, like it, none of the generators.
TRANSLATOR = "mistralai/codestral-2508"
TRANSLATOR_PROVIDER = {"order": ["mistral"], "allow_fallbacks": False}
PACING = PacingSpec(min_interval_s=3.0, max_requests_per_day=1700, request_timeout_s=900.0,
                    max_tries=6)  # fmt: skip


def _log(msg: str) -> None:
    print(msg, flush=True)


def _write_json(path: Path, doc) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=1, sort_keys=True, ensure_ascii=False) + "\n",
                    encoding="utf-8", newline="\n")  # fmt: skip


def _sample() -> list[dict]:
    return json.loads((OUT / "sample.json").read_text(encoding="utf-8"))["items"]


def _baseline(spec, model: str) -> dict[str, dict]:
    """Per run of ``model``: the record, the paper's text and the stored graph, parsed again."""
    graphs = {g["run_id"]: g for g in RunStore(spec.root / "graphs" / f"{model}.jsonl").records()}
    out = {}
    for rec in RunStore(spec.runs_dir / f"{model}.jsonl").records():
        g = graphs.get(rec["run_id"]) or {}
        parsed = None
        if g.get("gate_passed") and g.get("call"):
            try:
                parsed = parse_reply(g["call"]["response"]["content"])
            except ValueError:
                parsed = None
        out[rec["run_id"]] = {"record": rec, "gate_passed": bool(g.get("gate_passed")),
                              "model": parsed}  # fmt: skip
    return out


def draw(spec) -> None:
    rows = json.loads((spec.root / "analysis" / "summary.json").read_text(encoding="utf-8"))["rows"]
    rng = random.Random(SEED)
    items = []
    for model in MODELS:
        base = _baseline(spec, model)
        mine = sorted((r for r in rows if r["model"] == model), key=lambda r: r["run_id"])
        findings = {r["run_id"]: [f.code for f in diagnose(base[r["run_id"]]["model"],
                                                           gate_passed=base[r["run_id"]]["gate_passed"])]
                    for r in mine if r["stage"] not in ("request_error", "empty_answer", "unparsed")}  # fmt: skip
        pools = {
            "nonlinear": [r for r in mine if r["stage"] == "nonlinear"],
            "other": [r for r in mine if r["stage"] in OTHER_STAGES],
            "detached": [r for r in mine if r["stage"] == "usable"
                         and "detached" in findings[r["run_id"]]],
            "clean": [r for r in mine if r["stage"] == "usable" and not findings[r["run_id"]]],
        }  # fmt: skip
        for stratum, n in PER_MODEL.items():
            for r in rng.sample(pools[stratum], min(n, len(pools[stratum]))):
                b = base[r["run_id"]]
                item = {"id": r["run_id"], "model": model, "stratum": stratum,
                        "stage": r["stage"], "paper": r["paper"], "workflow": r["workflow"],
                        "temperature": r["temperature"], "findings": findings[r["run_id"]],
                        "pool": len(pools[stratum]),
                        "text_sha256": hashlib.sha256(
                            (b["record"].get("final_answer") or "").encode("utf-8")).hexdigest()}  # fmt: skip
                if stratum == "clean":
                    absent = sorted(set(KINDS) - constraint_kinds(b["model"]))
                    item["kind"] = rng.choice(absent) if absent else None
                items.append(item)
    _write_json(OUT / "sample.json", {
        "seed": SEED, "temperature": TEMPERATURE, "max_rounds": MAX_ROUNDS,
        "per_model": PER_MODEL, "feedback_version": FEEDBACK_VERSION,
        "models": {m: v["served_id"] for m, v in MODELS.items()}, "items": items})  # fmt: skip
    _log(str(Counter((i["model"], i["stratum"]) for i in items)))
    _log(str(Counter(i.get("kind") for i in items if i["stratum"] == "clean")))


def _client() -> ChatClient:
    key = os.environ.get("SCADS_API_KEY")
    if not key:
        sys.exit("SCADS_API_KEY is not set (set -a; . ~/.config/raiLP/secrets.env; set +a)")
    return ChatClient("https://llm.scads.ai/v1", key, pacing=PACING,
                      counter_path=OUT / "requests_per_day.scads.json",
                      on_retry=lambda n, wait, why: _log(f"  retry {n} in {wait:.0f}s: {why}"))  # fmt: skip


def _seed(*parts) -> int:
    digest = hashlib.sha256("|".join(map(str, (SEED, *parts))).encode("utf-8")).hexdigest()
    return int(digest[:8], 16) % 2**31


def evaluate(client: ChatClient, grapher, text: str) -> tuple[dict, Model | None]:
    """Gate, parse and check one text like a first answer of the study."""
    gate = notation(text).passed if text.strip() else False
    res = graph_answer(client, grapher, text) if gate else None
    model = res.model if res else None
    graph = {"gate_passed": gate,
             "metrics": asdict(graph_metrics(model)) if model else None,
             "core": asdict(core_metrics(model)) if model else None}  # fmt: skip
    stage = yield_stage({"status": "ok", "final_answer": text}, graph)
    parsed_ok = model is not None or not gate
    findings = diagnose(model, gate_passed=gate) if parsed_ok and text.strip() else None
    return {
        **graph,
        "stage": stage,
        "findings": [asdict(f) for f in findings] if findings is not None else None,
        "clean": findings == [],
        "kinds": sorted(constraint_kinds(model)) if model else None,
        "graph_call": res.call.to_record() if res else None,
        "graph_error": res.error if res else None,
        "graph_repairs": list(res.repairs) if res else [],
    }, model


def regraph(spec) -> None:
    """Parse every baseline draft again: the parser's test-retest agreement and its drift."""
    client = _client()
    store = RunStore(OUT / "regraph.jsonl")
    done = store.done_ids()
    for item in _sample():
        if item["id"] in done:
            continue
        base = _baseline(spec, item["model"])[item["id"]]
        try:
            ev, _ = evaluate(client, spec.grapher, base["record"].get("final_answer") or "")
        except EndpointError as exc:
            _log(f"stopped: {exc}")
            raise SystemExit(3) from exc
        store.append({"run_id": item["id"], "stratum": item["stratum"],
                      "stage_stored": item["stage"], **ev})  # fmt: skip
        _log(f"{item['id']}: {item['stage']} -> {ev['stage']}")


def _message(arm: str, item: dict, model: Model | None, gate: bool, rnd: int) -> str | None:
    if arm == "generic":
        return GENERIC_MESSAGE
    if arm == "checklist":
        return CHECKLIST_MESSAGE
    if arm == "feedback":
        findings = diagnose(model, gate_passed=gate)
        return feedback_message(findings) if findings else None
    if rnd > 0:
        return None
    if arm == "add":
        return steering_message("add", model, item["kind"]) if item.get("kind") else None
    return steering_message(arm, model)


def revise(spec, model_key: str) -> None:
    if model_key not in MODELS:
        sys.exit(f"unknown model {model_key!r}; one of {sorted(MODELS)}")
    prov = harness_provenance(REPO)
    if prov["git_dirty"]:
        sys.exit("the working tree has uncommitted changes; commit first")
    client = _client()
    served = MODELS[model_key]
    store = RunStore(OUT / "revisions" / f"{model_key}.jsonl")
    done = store.done_ids()
    base = _baseline(spec, model_key)
    for item in (i for i in _sample() if i["model"] == model_key):
        b = base[item["id"]]
        draft = b["record"].get("final_answer") or ""
        paper = spec.papers[item["paper"]].input_text()
        for arm in ARMS["clean" if item["stratum"] == "clean" else "repair"]:
            run_id = f"{item['id']}#{arm}"
            if run_id in done:
                continue
            messages = [{"role": "system", "content": prompts.system_prompt("ZS")},
                        {"role": "user", "content": prompts.opening_message(paper)},
                        {"role": "assistant", "content": draft}]  # fmt: skip
            current, gate, stage, clean = b["model"], b["gate_passed"], item["stage"], False
            rounds: list[dict] = []
            max_rounds = MAX_ROUNDS if item["stratum"] != "clean" else 1
            status = "ok"
            for rnd in range(max_rounds):
                if rnd > 0 and (clean or rounds[-1]["findings"] is None):
                    break  # resolved, or the parser failed on the revision (no findings to send)
                message = _message(arm, item, current, gate, rnd)
                if message is None:
                    status = "skipped" if not rounds else status
                    break
                messages.append({"role": "user", "content": message})
                body = {"model": served["served_id"], "messages": list(messages),
                        "temperature": TEMPERATURE, "seed": _seed(item["id"], arm, rnd),
                        "max_tokens": MAX_TOKENS, **served["extra"]}  # fmt: skip
                try:
                    call = client.complete(body, describe=f"{run_id} round {rnd}")
                    answer = call.content.strip()
                    ev, current = evaluate(client, spec.grapher, answer)
                except EndpointError as exc:
                    if exc.transient:
                        _log(f"stopped: {exc}")
                        raise SystemExit(3) from exc
                    status = f"error: {str(exc)[:300]}"
                    break
                gate, stage, clean = ev["gate_passed"], ev["stage"], ev["clean"]
                rounds.append({"round": rnd, "message": message, "call": call.to_record(),
                               "answer": answer, **ev})  # fmt: skip
                messages.append({"role": "assistant", "content": answer})
            store.append({
                "run_id": run_id, "id": item["id"], "model": model_key, "arm": arm,
                "stratum": item["stratum"], "kind": item.get("kind") if arm == "add" else None,
                "status": status, "rounds": rounds,
                "final_stage": stage if rounds else item["stage"],
                "final_clean": clean if rounds else None,
                "feedback_version": FEEDBACK_VERSION, "prompt_version": prompts.PROMPT_VERSION,
                "grapher": spec.grapher.served_id, "grapher_prompts": grapher_fingerprint(),
                "provenance": prov})  # fmt: skip
            _log(f"{run_id}: {item['stage']} -> {stage if rounds else status}"
                 f"{' clean' if clean else ''} ({len(rounds)} round(s))")  # fmt: skip


def _texts(spec) -> list[dict]:
    """The baseline draft and the final text of every arm, per sampled draft."""
    out = []
    for model in MODELS:
        base = _baseline(spec, model)
        revs = {r["run_id"]: r for r in RunStore(OUT / "revisions" / f"{model}.jsonl").records()}
        for item in (i for i in _sample() if i["model"] == model):
            texts = {"baseline": base[item["id"]]["record"].get("final_answer") or ""}
            for arm in ARMS["clean" if item["stratum"] == "clean" else "repair"]:
                r = revs.get(f"{item['id']}#{arm}")
                if r and r["rounds"]:
                    texts[arm] = r["rounds"][-1]["answer"]
            for arm, text in texts.items():
                if text.strip():
                    out.append({"key": f"{item['id']}#{arm}", "id": item["id"], "arm": arm,
                                "model": model, "stratum": item["stratum"], "text": text,
                                "text_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()})  # fmt: skip
    # The six published formulations calibrate the translator, as in the check of 2026-10-07.
    for path in sorted((spec.root / "references").glob("P*.md")):
        if path.stem[1:].rstrip("b").isdigit():
            text = path.read_text(encoding="utf-8")
            out.append({"key": f"ref:{path.stem}#reference", "id": f"ref:{path.stem}",
                        "arm": "reference", "model": "published", "stratum": "reference",
                        "text": text,
                        "text_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()})  # fmt: skip
    return out


def solve(spec) -> None:
    """The study's solvability check on every text: translate, run with CBC, repair the code."""
    key = os.environ.get("OPENROUTER_API_KEY")
    if not key:
        sys.exit("OPENROUTER_API_KEY is not set")
    pacing = PacingSpec(min_interval_s=2.0, max_requests_per_day=1500, request_timeout_s=600.0,
                        max_tries=4)  # fmt: skip
    client = ChatClient("https://openrouter.ai/api/v1", key, pacing=pacing,
                        counter_path=OUT / "requests_per_day.translator.json")  # fmt: skip
    path = OUT / "solve.jsonl"
    done = {r["key"] for r in sc._read_jsonl(path) if r["final"]}
    for t in _texts(spec):
        if t["key"] in done:
            continue
        messages = [{"role": "system", "content": sc.SYSTEM},
                    {"role": "user", "content": sc.CALL + t["text"]}]  # fmt: skip
        for rnd in range(sc.MAX_REPAIRS + 1):
            body = {"model": TRANSLATOR, "messages": list(messages), "temperature": 0.0,
                    "seed": sc.SEED, "max_tokens": 16000, "provider": TRANSLATOR_PROVIDER,
                    "usage": {"include": True}}  # fmt: skip
            try:
                call = client.complete(body, describe=f"translator {t['key']} round {rnd}")
            except EndpointError as exc:
                _log(f"stopped: {exc}")
                raise SystemExit(3) from exc
            code = sc._code(call.content)
            result = sc._run(code) if code else {"outcome": "no_code"}
            final = result["outcome"] != "code_error" or rnd == sc.MAX_REPAIRS
            sc._append(path, {**{k: t[k] for k in ("key", "id", "arm", "model", "stratum",
                                                   "text_sha256")},
                              "round": rnd, "prompt_version": sc.PROMPT_VERSION, "translator": TRANSLATOR,
                              "call": call.to_record(), "result": result, "final": final})  # fmt: skip
            _log(f"{t['key']} round {rnd}: {result['outcome']}")
            if final:
                break
            error = "\n".join((result.get("stderr_tail") or "").strip().splitlines()[-25:])
            messages += [{"role": "assistant", "content": call.content},
                         {"role": "user", "content": sc.REPAIR + error}]  # fmt: skip


def main() -> int:
    steps = {"draw": draw, "regraph": regraph, "revise": revise, "solve": solve}
    if len(sys.argv) < 2 or sys.argv[1] not in steps:
        sys.exit(__doc__)
    spec = load_study(REPO / STUDY)
    if sys.argv[1] == "revise":
        if len(sys.argv) < 3:
            sys.exit("revise needs a model")
        revise(spec, sys.argv[2])
    else:
        steps[sys.argv[1]](spec)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
