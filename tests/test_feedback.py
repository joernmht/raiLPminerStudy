from __future__ import annotations

import pytest

from genstudy.feedback import (
    CHECKLIST_MESSAGE,
    GENERIC_MESSAGE,
    constraint_kinds,
    diagnose,
    feedback_message,
    is_clean,
    steering_message,
)
from genstudy.graphing import Constraint, Model, ObjectiveFunction, Variable


def var(n: int, domain: str = "binary") -> Variable:
    return Variable(Number=n, Abbreviation=f"x{n}", Name=f"var {n}", Description="", Domain=domain)


def con(n: int, variables: list[int], linear: bool = True, name: str | None = None) -> Constraint:
    return Constraint(Name=name or f"c{n}", Number=n, equation=f"expr{n} <= 1", description="",
                      VariablesIncluded=variables, Linear=linear)  # fmt: skip


def obj(variables: list[int], linear: bool = True) -> ObjectiveFunction:
    return ObjectiveFunction(Name="total delay", Number=0, equation="min sum d", description="",
                             VariablesIncluded=variables, Linear=linear)  # fmt: skip


def model(variables, objectives, constraints, contains=True) -> Model:
    return Model(ContainsFormulation=contains, variablesInModel=variables,
                 objective_functions=objectives, constraints=constraints)  # fmt: skip


CLEAN = model([var(1), var(2, "continuous")], [obj([1, 2])], [con(1, [1, 2]), con(2, [2])])


def codes(m: Model | None, **kw) -> list[str]:
    return [f.code for f in diagnose(m, **kw)]


def test_clean_model_has_no_finding() -> None:
    assert codes(CLEAN) == []
    assert is_clean(CLEAN)
    with pytest.raises(ValueError):
        feedback_message([])


def test_no_formulation() -> None:
    assert codes(None) == ["no_formulation"]
    assert codes(CLEAN, gate_passed=False) == ["no_formulation"]
    assert codes(model([], [], [], contains=False)) == ["no_formulation"]


def test_objective_count_and_nonlinear_and_integer() -> None:
    m = model([var(1, "continuous")], [], [con(1, [1], linear=False, name="headway")])
    assert codes(m) == ["objective_count", "nonlinear", "no_integer"]
    text = feedback_message(diagnose(m))
    assert "headway: expr1 <= 1" in text and "exactly one objective" in text
    two = model([var(1)], [obj([1]), obj([1])], [con(1, [1])])
    assert diagnose(two)[0].count == 2


def test_detached_block_names_its_elements() -> None:
    m = model([var(1), var(2), var(3)], [obj([1])], [con(1, [1]), con(2, [2, 3], name="dwell")])
    (f,) = diagnose(m)
    assert f.code == "detached" and f.count == 3
    assert any(i.startswith("dwell") for i in f.items)
    assert "variable x2 (var 2)" in f.items


def test_no_core_unused_and_dangling() -> None:
    m = model([var(1), var(2), var(3)], [obj([1])], [con(1, [2, 9])])
    assert codes(m) == ["no_core", "unused", "dangling"]


def test_long_lists_are_cut() -> None:
    cons = [con(i, [1], linear=False) for i in range(1, 20)]
    text = feedback_message(diagnose(model([var(1)], [obj([1])], cons)))
    assert "and 7 more" in text


def test_kinds_and_steering() -> None:
    m = model([var(1)], [obj([1])], [con(1, [1], name="Minimum headway"), con(2, [1], name="x")])
    assert constraint_kinds(m) == {"headway"}
    assert "1 families of decision variables and 2 families of constraints" in steering_message(
        "grow", m
    )
    assert "fewer" in steering_message("shrink", m)
    assert "dwell time constraints" in steering_message("add", m, "dwell")
    with pytest.raises(ValueError):
        steering_message("add", m, "nothing")
    assert "structural check" not in GENERIC_MESSAGE


def test_integer_variables_outside_the_core() -> None:
    m = model([var(1, "continuous"), var(2)], [obj([1])], [con(1, [1]), con(2, [2])])
    assert codes(m) == ["no_integer", "detached"]
    assert "linked to the objective function" in feedback_message(diagnose(m))


def test_checklist_explains_the_remedies_and_carries_no_diagnosis() -> None:
    # every remedy of the feedback for a nonlinear expression is in the checklist, word for word
    bad = model([var(1)], [obj([1])], [con(1, [1], linear=False, name="headway")])
    remedy = feedback_message(diagnose(bad)).split("Replace each of them by ")[1].split(".\n")[0]
    remedy = remedy.split("\n")[0].rstrip(".")
    assert remedy in CHECKLIST_MESSAGE
    for word in ("headway", "found", "An automatic"):
        assert word not in CHECKLIST_MESSAGE
    assert CHECKLIST_MESSAGE.endswith(GENERIC_MESSAGE.split("as it is. ")[1])
