"""Graph feedback and steering: what the graph of a draft says back to its author.

The structural checks decide whether an answer states a usable MILP. This module turns the
same graph into text for the generating model, deterministically and without a model call:

* :func:`diagnose` lists the **findings** of a parsed answer: the objective count, nonlinear
  expressions, missing integer variables, parts that share no variable with the objective
  (the complement of the coherent core), variables used by no equation and references to
  undeclared variables. Each finding names the elements it concerns, as the parser named them.
* :func:`feedback_message` writes the findings as a revision request, and
  :data:`GENERIC_MESSAGE` is the control: a request to revise that carries no finding.
  :data:`CHECKLIST_MESSAGE` is the second control: it explains every check and its remedy in the
  words of the feedback, but does not say which check failed or which element is concerned.
* :func:`steering_message` writes a **direction** instead of a defect: a larger model, a smaller
  one, or one with a kind of railway constraint that the graph does not contain
  (:func:`constraint_kinds`, keywords on the names and descriptions of the constraints).

A draft is **clean** (:func:`is_clean`) when it has no finding, which is stricter than the
yield stage ``usable``: a usable MILP may carry detached parts (ADR-0007). Decided 2026-12-12
(docs/adr/0011).
"""

from __future__ import annotations

from dataclasses import dataclass

from genstudy.graphing import Equation, Model
from genstudy.metrics import _component, build_graph

#: 2026.12.2 adds the checklist; the texts of 2026.12.1 are unchanged.
FEEDBACK_VERSION = "2026.12.2"
#: At most this many elements are listed per finding; the rest is counted.
MAX_LISTED = 12

RETURN = (
    "Return the complete revised MILP (sets, parameters, decision variables with their "
    "domains, objective function and constraints) in mathematical notation."
)
#: The control arm: a second attempt without any information from the graph.
GENERIC_MESSAGE = (
    "Please review your formulation, correct any errors you find, and keep everything else "
    "as it is. " + RETURN
)
#: The remedies of :func:`_finding_text` without the diagnosis: the same text for every draft.
CHECKLIST_MESSAGE = (
    "Please check your formulation against the following list and correct every point that it "
    "does not meet:\n"
    "1. The answer writes out a formulation: an objective function and constraints written as "
    "mathematical expressions, not described in words or given only as program code.\n"
    "2. The formulation states exactly one objective function. Several objective functions are "
    "replaced, for example, by their weighted sum.\n"
    "3. All expressions are linear in the decision variables, as a MILP contains only linear "
    "expressions. Replace each nonlinear expression by an equivalent linear formulation, for "
    "example big-M constraints with a binary variable for a conditional or disjunctive rule, and "
    "auxiliary variables with linear bounds for an absolute value, a maximum, a minimum or the "
    "product of a binary and a bounded variable.\n"
    "4. The domain of every decision variable is declared, and the discrete decisions of the "
    "problem are modeled with binary or integer variables that are linked to the objective "
    "function, directly or through constraints.\n"
    "5. Every constraint shares decision variables, directly or through other constraints, with "
    "the objective function. Other elements cannot change the optimum. Link them to the rest of "
    "the model through common decision variables, or remove them.\n"
    "6. Every declared decision variable appears in the objective function or in a constraint. "
    "Use the others in the model or remove them.\n"
    "7. Every decision variable that an equation refers to is declared with its domain.\n\n"
    "Keep everything else as it is. " + RETURN
)
FEEDBACK_HEAD = (
    "An automatic structural check has read your formulation as a graph of decision "
    "variables and equations. It found the following:"
)
FEEDBACK_TAIL = "Revise the formulation so that these findings are resolved, and keep everything else as it is. "

#: Kinds of railway constraints that a graph can be steered towards, with the keywords that
#: evidence them in a constraint's name or description and the wording of the request.
KINDS: dict[str, tuple[tuple[str, ...], str]] = {
    "headway": (
        ("headway", "separation"),
        "headway constraints (a minimum time separation between consecutive trains on the "
        "same track section or at the same station)",
    ),
    "dwell": (
        ("dwell",),
        "dwell time constraints (a minimum, and where sensible a maximum, stopping time of "
        "each train at each station)",
    ),
    "cancellation": (
        ("cancel",),
        "cancellation decisions (a binary variable per train or trip, with constraints that "
        "switch the timing constraints of a cancelled train off, and a penalty in the "
        "objective function)",
    ),
    "capacity": (
        ("capacity",),
        "station or track capacity constraints (a limit on the number of trains that occupy "
        "a station or a track section at the same time)",
    ),
    "running": (
        ("running time", "run time", "travel time"),
        "running time constraints (a minimum running time of each train on each section "
        "between two stations)",
    ),
}


@dataclass(frozen=True)
class Finding:
    """One result of the structural check: a code, and the elements it names."""

    code: str
    items: tuple[str, ...] = ()
    count: int = 0


def _label(eq: Equation) -> str:
    text = " ".join(eq.equation.split())
    return f"{eq.Name}: {text}" if text else eq.Name


def diagnose(model: Model | None, *, gate_passed: bool = True) -> list[Finding]:
    """The findings of a parsed answer, in the order of the yield pipeline."""
    if model is None or not gate_passed or not model.ContainsFormulation:
        return [Finding("no_formulation")]
    out: list[Finding] = []
    objectives, constraints = model.objective_functions, model.constraints
    n_obj = len(objectives)
    if n_obj != 1:
        out.append(Finding("objective_count", tuple(o.Name for o in objectives), n_obj))
    nonlinear = [e for e in (*objectives, *constraints) if not e.Linear]
    if nonlinear:
        out.append(Finding("nonlinear", tuple(_label(e) for e in nonlinear), len(nonlinear)))
    nodes, adj, dangling = build_graph(model)
    by_number = {v.Number: v for v in model.variablesInModel}
    integer = {v.Number for v in model.variablesInModel if v.Domain in ("binary", "integer")}
    if not integer:
        out.append(Finding("no_integer"))
    if n_obj == 1:
        reach = _component(("o", 0), adj)
        cut_c = [c for i, c in enumerate(constraints) if ("c", n_obj + i) not in reach]
        cut_v = [
            v
            for v in model.variablesInModel
            if ("v", v.Number) not in reach and adj[("v", v.Number)]
        ]
        if not any(kind == "c" for kind, _ in reach):
            out.append(Finding("no_core"))
        else:
            if integer and not any(("v", n) in reach for n in integer):
                out.append(Finding("no_integer", ("detached",)))
            if cut_c or cut_v:
                items = tuple(_label(c) for c in cut_c) + tuple(
                    f"variable {v.Abbreviation} ({v.Name})" for v in cut_v
                )
                out.append(Finding("detached", items, len(items)))
    unused = [by_number[n] for kind, n in sorted(nodes) if kind == "v" and not adj[(kind, n)]]
    if unused:
        out.append(
            Finding("unused", tuple(f"{v.Abbreviation} ({v.Name})" for v in unused), len(unused))
        )
    if dangling:
        out.append(Finding("dangling", (), dangling))
    return out


def is_clean(model: Model | None, *, gate_passed: bool = True) -> bool:
    return not diagnose(model, gate_passed=gate_passed)


def _listed(items: tuple[str, ...]) -> str:
    shown = "".join(f"\n  - {i}" for i in items[:MAX_LISTED])
    more = len(items) - MAX_LISTED
    return shown + (f"\n  - and {more} more" if more > 0 else "")


def _finding_text(f: Finding) -> str:
    if f.code == "no_formulation":
        return (
            "The answer does not write out a formulation: the check needs an objective "
            "function and constraints written as mathematical expressions, not described in "
            "words or given only as program code."
        )
    if f.code == "objective_count":
        if f.count == 0:
            return (
                "No objective function is written out as a mathematical expression. State "
                "exactly one objective function."
            )
        return (
            f"The formulation states {f.count} objective functions:{_listed(f.items)}\n"
            "  State exactly one objective function, for example their weighted sum."
        )
    if f.code == "nonlinear":
        return (
            f"{f.count} expression(s) are not linear in the decision variables:"
            f"{_listed(f.items)}\n"
            "  A MILP contains only linear expressions. Replace each of them by an equivalent "
            "linear formulation, for example big-M constraints with a binary variable for a "
            "conditional or disjunctive rule, and auxiliary variables with linear bounds for "
            "an absolute value, a maximum, a minimum or the product of a binary and a "
            "bounded variable."
        )
    if f.code == "no_integer":
        if f.items:
            return (
                "No binary or integer decision variable is linked to the objective function: "
                "the part of the model that the objective optimizes is a linear program and "
                "not a MILP. Link the discrete decisions to the objective function, directly "
                "or through constraints."
            )
        return (
            "No decision variable is declared binary or integer, so the model is a linear "
            "program and not a MILP. Declare the domain of every decision variable, and "
            "model the discrete decisions of the problem with binary or integer variables."
        )
    if f.code == "no_core":
        return (
            "No constraint shares a decision variable with the objective function, so the "
            "constraints cannot affect what is optimized. Link the objective function and "
            "the constraints through common decision variables."
        )
    if f.code == "detached":
        return (
            f"{f.count} element(s) share no decision variable, directly or through other "
            f"constraints, with the objective function:{_listed(f.items)}\n"
            "  They cannot change the optimum. Link them to the rest of the model through "
            "common decision variables, or remove them."
        )
    if f.code == "unused":
        return (
            f"{f.count} declared decision variable(s) appear in no objective function and no "
            f"constraint:{_listed(f.items)}\n  Use them in the model or remove them."
        )
    if f.code == "dangling":
        return (
            f"{f.count} reference(s) in the equations point to decision variables that are "
            "not declared. Declare every decision variable with its domain."
        )
    raise ValueError(f"unknown finding {f.code!r}")


def feedback_message(findings: list[Finding]) -> str:
    """The revision request of the feedback arm (an empty list has no message)."""
    if not findings:
        raise ValueError("a clean draft gets no feedback")
    body = "\n".join(f"{i}. {_finding_text(f)}" for i, f in enumerate(findings, start=1))
    return f"{FEEDBACK_HEAD}\n{body}\n\n{FEEDBACK_TAIL}{RETURN}"


def constraint_kinds(model: Model) -> set[str]:
    """The kinds of :data:`KINDS` evidenced by a constraint's name or description."""
    texts = [f"{c.Name} {c.description}".lower() for c in model.constraints]
    return {k for k, (words, _) in KINDS.items() if any(w in t for t in texts for w in words)}


def _size(model: Model) -> str:
    return (
        f"The graph of your formulation has {len(model.variablesInModel)} families of "
        f"decision variables and {len(model.constraints)} families of constraints."
    )


def steering_message(direction: str, model: Model, kind: str | None = None) -> str:
    """The request of a steering arm: ``grow``, ``shrink`` or ``add`` (with ``kind``)."""
    if direction == "grow":
        return (
            f"{_size(model)} Extend it into a more detailed model of the same problem: add "
            "operational aspects of the described problem that it does not cover yet, as "
            "further constraints and, where they need them, further decision variables. "
            "Every added constraint must share decision variables with the rest of the "
            "model, and every expression must stay linear. Keep the existing parts. " + RETURN
        )
    if direction == "shrink":
        return (
            f"{_size(model)} Reduce it to its essential core: a smaller model of the same "
            "problem with clearly fewer families of decision variables and constraints, "
            "which keeps the main decisions and the objective. Remove secondary aspects "
            "instead of merging several constraints into one expression, and keep every "
            "expression linear. " + RETURN
        )
    if direction == "add":
        if kind not in KINDS:
            raise ValueError(f"unknown kind {kind!r}")
        return (
            f"The graph of your formulation contains no {KINDS[kind][1]}. Add them to the "
            "model, linked to the existing decision variables, with further decision "
            "variables only where they are needed, and keep every expression linear. Keep "
            "the rest of the model as it is. " + RETURN
        )
    raise ValueError(f"unknown direction {direction!r}")
