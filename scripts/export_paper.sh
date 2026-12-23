#!/bin/bash
# Copy Paper 0's generated numbers, tables and figures into its Overleaf checkout:
#
#   scripts/export_paper.sh ~/6a7cb7f3670577d85a762b35
#
# Macros and tables go to generated/ (\input by Main.tex), figures to figures/. The
# files are produced by `python -m genstudy analyze` and scripts/{regression,
# domain_vectors,name_topics,yield_figures,paper_numbers,ablation_t0,steer_report,example_figure}.py; nothing is
# edited on the way.
set -eu
PAPER=${1:?usage: scripts/export_paper.sh <paper checkout>}
cd "$(dirname "$0")/.."
A=studies/paper0_2026/analysis
mkdir -p "$PAPER/generated" "$PAPER/figures"
for f in results_macros regression_macros domain_macros paper_macros ablation_macros \
         tab_yield tab_fingerprint tab_types tab_papers; do
  cp "$A/$f.tex" "$PAPER/generated/$f.tex"
done
B=studies/benchmark_workflows_2026  # workflows + validator (ADR-0010; replaces the model-only check in the paper)
cp "$B/benchmark_macros.tex" "$PAPER/generated/benchmark_macros.tex"
cp "$B/tab_benchmark.tex" "$PAPER/generated/tab_benchmark.tex"
cp "$B/tab_benchmark_inputs.tex" "$PAPER/generated/tab_benchmark_inputs.tex"
S=studies/steer_2026  # feedback and steering (ADR-0011): scripts/steer_report.py
for f in steer_macros tab_steer_repair tab_steer_steering tab_steer_solve tab_steer_requests \
         example_macros; do
  cp "$S/$f.tex" "$PAPER/generated/$f.tex"
done
cp "$S/fig_steer.pdf" "$PAPER/figures/fig_steer.pdf"
cp "$S/fig_example.pdf" "$PAPER/figures/fig_example.pdf"  # scripts/example_figure.py
cp "$A/yield_sankey.pdf" "$PAPER/figures/fig_yield_sankey.pdf"
cp "$A/domain.pdf" "$PAPER/figures/fig_domain.pdf"
cp "$A/topics.pdf" "$PAPER/figures/fig_constraint_types.pdf"
echo "exported to $PAPER (generated/, figures/)"
