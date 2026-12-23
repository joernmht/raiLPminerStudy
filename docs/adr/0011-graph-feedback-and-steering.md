# ADR-0011: Graph feedback and steering on a subset; no calibration of the workflow

**Status:** accepted (2026-12-12; design and outcomes written down before the first request).

## Context

Joern, 2026-12-12: LP fingerprinting is dropped as a contribution of Paper 0. In its place:
graph-analytics-based **testing and steering**. "Select a subset, and test graph based feedback
and steering in the process as a possible contribution (more complex, less complex, this kind of
constraint, make steering directions that make sense). Use scads to test the improvements. Also
we need solving on those selected subsets, both unfeedbacked and feedbacked." raiLPminer is the
harness. He also asked for a critical review of a second idea: a self-steering harness that
fits its setup to a model by letting the model draft five randomized standard problems.

So far the graph only judges: a draft is usable or it is not (ADR-0005, ADR-0007). The findings
behind that verdict (which expressions are nonlinear, which constraints share no variable with
the objective) are deterministic and name the elements they concern, so they can be sent back
to the model that wrote the draft.

## Decision 1: the calibration idea is checked on the records and not built

`scripts/autofit_check.py` (no request, output `studies/paper0_2026/analysis/autofit.json`):

- What there is to win is small. Picking a workflow at random costs 0.15 of usable share against
  each model's best workflow (mean of five models, Experiment 1); always taking
  Parallelization-Selection costs 0.06.
- The choice needs many runs. Even when the probe is the target task itself, 5 runs per workflow
  (20 runs) leave a regret of 0.07, and it takes about 8 per workflow to match the fixed default.
- A probe on other problems does not transfer. The workflow that does best on the 30 public
  benchmark problems (ADR-0010; 120 runs per model) has a regret of 0.08 to 0.09 on the railway
  paper, worse than the fixed default.

A calibration on five problems therefore cannot beat a fixed default with these models, and the
paper says so in one paragraph. Railway problems randomized systematically could transfer better
than word problems; that needs workflows x several inputs x models (about 1,100 requests for a
first test) and is left open until the feedback results show whether the workflow still matters
once a draft is revised against its graph. The steering below is the adaptive part instead: it
acts on each draft and needs no knowledge of the model.

## Decision 2: the feedback and steering experiment

`genstudy/feedback.py` (findings and messages, no model call), `scripts/steer.py`, outputs in
`studies/steer_2026/`.

- **Subset** (seed 20261212): per model 10 drafts that fail on linearity, up to 3 that fail
  another check (objective count, no integer variable in the core, no core, no formulation),
  4 usable drafts with detached parts and 10 clean drafts (usable, no finding): 108 drafts of
  GLM-5.3-Flash, DeepSeek-V4.1-Flash, gpt-oss-120b and Qwen3.8-27B, from all papers and workflows.
  MiniMax-M3 is no longer served, so its drafts are not revised. gpt-oss and Qwen wrote their
  drafts on DeepInfra (ADR-0004) and revise them on ScaDS, which serves them again.
- **Revision** = one request to the model that wrote the draft, temperature 0.6: the general
  system prompt, the opening message with the paper's introduction, the draft as the answer,
  and the request. Drafts of all four workflows are revised in this one form.
- **Arms on drafts with findings**: `feedback` (the findings, with the elements they name) and
  `generic` (a request to review and correct, without any finding). The generic arm is the
  control: without it, a gain could be the second attempt alone. A second round follows while
  the revision still has findings (at most two rounds per arm).
- **Arms on clean drafts**: `grow` (a more detailed model; the request states the graph's
  size), `shrink` (an essential core), `add` (a kind of railway constraint that the graph does
  not contain: headway, dwell time, cancellation, capacity or running time, found by keywords in
  the constraints' names and descriptions; drawn among the absent kinds) and `generic` (what a
  revision without a reason costs). One round each.
- Every revision passes the gate, the parser (Gemma-4, unchanged settings) and the checks like a
  first answer. `regraph` parses the 108 baseline drafts again, which gives the parser's
  test-retest agreement on stage and size two months after the main study.
- **Solving**: the solvability check of 2026-10-07 unchanged (`scripts/solve_check.py`:
  Devstral 2 translates the text to PuLP as written and invents a small instance, CBC solves, up
  to two repairs of the code) on every baseline draft and on the final text of every arm. The
  input papers are CC BY, so the texts may go to OpenRouter. Estimated cost: about 400 texts,
  650 requests, under 5 USD.

**Amendment (2026-12-12, before the first translation):** OpenRouter no longer offers Devstral 2.
The translator is `mistralai/codestral-2508` (provider Mistral), the vendor's current code model
and none of the generators; prompts, repair rounds and solver are unchanged. The six published
formulations are translated again as its calibration (Devstral: 2 of 6 optimal), and the numbers
of this check are not compared with those of 2026-10-07.

## Outcomes fixed in advance

1. Repair: share of drafts with findings that are clean after one and after two rounds, and
   share at stage `usable`, `feedback` against `generic` (paired by draft; exact McNemar test).
2. Per finding of the baseline draft: share resolved in the final revision, by arm.
3. Harm: share of clean drafts that are no longer clean, or no longer usable, after `generic`,
   `grow`, `shrink` and `add`.
4. Steering compliance, measured on the graph: `grow` raises and `shrink` lowers the number of
   constraint families (and by how much, against the change under `generic`); `add` yields a
   constraint of the requested kind inside the core (against the share under `generic`).
5. Solving: outcome of the solvability check (optimal, infeasible, not expressible, code error)
   for baseline, `feedback` and `generic`, and for the steered texts.

The parser's test-retest agreement bounds every difference above: a change of size is read
against the change between two parses of the same text.

## Consequences

- ScaDS: about 800 requests (generators and parser), one process, the study's pacing (3 s gap,
  daily cap 1,700 in `studies/steer_2026/requests_per_day.scads.json`), model after model.
- The experiment is exploratory and was designed after the main study's results were known. It
  revises drafts of the main study and does not change any of its records or numbers.
- The subset is stratified, not proportional: its repair rates are rates per stratum, and the
  paper must not read them as a yield of the whole study.

## Amendment (2026-12-23, before the first request of the new arm): a checklist arm

An isolated review of the manuscript pointed out that the feedback request does two things at
once: it says **which** elements are defective, and it explains **how** such a defect is
resolved. The generic request does neither. The comparison of the two arms can therefore not
say whether the graph or the explanation repairs the draft. Joern, 2026-12-23: "Run the
experiment."

- **Arm `checklist`** on the same 68 drafts with findings: one fixed text
  (`genstudy.feedback.CHECKLIST_MESSAGE`) that lists every check with the remedy in the words of
  the feedback request, without the result of the check and without naming an element. Model,
  settings, parser, seeds and the second round (while findings remain) are as in the other arms.
- **Outcomes fixed in advance.** Primary: share of drafts that are clean after at most two
  rounds, `feedback` against `checklist` (the value of the diagnosis) and `checklist` against
  `generic` (the value of the explanation), each paired by draft with the exact McNemar test,
  p-values adjusted for the two comparisons (Holm). Secondary: clean after one round, resolved
  nonlinear and detached defects, usable, change in size, and the solvability check on the final
  texts. All results are reported, whichever way they point.
- **Limits.** The arm runs eleven days after the others, on the same served model ids. A change
  of a served model in between cannot be excluded.
- **Cost.** At most 136 revisions and 136 parses on ScaDS (free of charge, one process, study
  pacing); about 120 translator requests on OpenRouter, below 1 USD (932 requests cost 3.60 USD).
