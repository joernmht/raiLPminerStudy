"""The linearity audit on a tablet, one page per answer: 40 checks in one PDF.

    ~/.venvs/genstudy-analysis/bin/python scripts/audit_short.py build
    ~/.venvs/genstudy-analysis/bin/python scripts/audit_short.py send
    ~/.venvs/genstudy-analysis/bin/python scripts/audit_short.py read

The forms of ``scripts/audit_forms.py`` (ADR-0008) hold 100 answers in full and were never filled
in. This is the part that the paper needs: the 40 answers of the linearity audit
(``audit/nonlinear_labels.json``), in a seeded random order and without the class proposed there.
A page shows the tick boxes, the equations that the parser marked as nonlinear, the passages of
the answer where they stand, and the lines of the answer that introduce their symbols. The full
answers follow at the end, linked from every page. Passages and lines are found by the tokens
they share with the equation; no model is involved. ``read`` fetches the annotated copy, decides
each box by its ink and compares the ticks with the proposed classes
(``audit/short/marks.json``).
"""

from __future__ import annotations

import json
import math
import random
import re
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import audit_forms as af

from genstudy.config import load_study
from genstudy.graphing import parse_reply

SEED = 20261223
NAME = "P0 40 linearity checks"
REMOTE = "/Papers/Audit P0"
KINDS = [
    ("binary", r"binary\,×\,variable"),
    ("logic", "if-then"),
    ("piecewise", r"\textbar{}·\textbar{}, max, min"),
    ("continuous", r"cont\,×\,cont, ÷, \^{}"),
]
MAX_LINES, MAX_CHARS = 9, 420
#: LaTeX words that carry no meaning for the search.
STOP = set(
    [
        "left",
        "right",
        "big",
        "Big",
        "bigl",
        "bigr",
        "sum",
        "forall",
        "in",
        "le",
        "leq",
        "ge",
        "geq",
        "cdot",
        "times",
        "quad",
        "qquad",
        "text",
        "mathrm",
        "mathbf",
        "mathcal",
        "mathbb",
        "begin",
        "end",
        "aligned",
        "align",
        "cases",
        "frac",
        "dfrac",
        "tfrac",
        "min",
        "max",
        "and",
        "for",
        "all",
        "the",
        "of",
        "to",
        "is",
        "if",
        "label",
        "tag",
        "displaystyle",
        "limits",
        "operatorname",
    ]
)
HEAD = r"""\fancyhead[L]{\small\sffamily Check NO of NTOTAL}
\fancyhead[R]{\small\sffamily Paper 0 · linearity}
"""


def grams(s: str) -> list[str]:
    """Letter triples of a formula or text, without spaces, braces and LaTeX commands for layout."""
    s = re.sub(
        r"\\(?:text|mathrm|mathit|mathbf|mathcal|mathbb|operatorname|bar|hat|tilde)\b", "", s
    )
    s = re.sub(
        r"\\(?:left|right|bigl?|bigr?|Bigl?|Bigr?|quad|qquad|cdot|times|tag|,|;|!)|\\(?=[A-Za-z])",
        "",
        s,
    )
    s = re.sub(r"<=|\\leq?|≤|leq", "≤", re.sub(r">=|\\geq?|≥|geq", "≥", s))
    s = re.sub(r"[\s{}$*·&|`]", "", s)
    return [s[i : i + 3] for i in range(len(s) - 2)]


def blocks(markdown: str) -> list[str]:
    """The answer in display formulas, table rows, list items and paragraphs."""
    text = re.sub(
        r"\\\[(.*?)\\\]", lambda m: "$$" + m.group(1).strip() + "$$", markdown, flags=re.S
    )
    text = re.sub(r"\$\$(.*?)\$\$",
                  lambda m: "\n\n$$" + re.sub(r"\s*\n\s*", " ", m.group(1)).strip() + "$$\n\n",
                  text, flags=re.S)  # fmt: skip
    out = []
    for para in re.split(r"\n\s*\n", text):
        rows = para.strip().split("\n")
        if len(rows) > 1 and not para.lstrip().startswith(("```", "$$", "\\begin")):
            out += [r for r in rows if r.strip()]
        elif para.strip():
            out.append(para.strip())
    return [b for b in out if not re.fullmatch(r"[\s|:\-=*_#]+", b)]


def passages(answer: str, equation: str, run_id: str = "") -> list[int]:
    """The block that shares the most (rare) letter triples with ``equation``."""
    bs = blocks(answer)
    bags = [Counter(grams(b)) for b in bs]
    df = Counter(t for b in bags for t in b)
    weight = {t: math.log(1 + len(bs) / n) for t, n in df.items()}
    want = Counter(grams(equation))
    best, score = 0, -1.0
    for i, bag in enumerate(bags):
        shared = sum(min(n, bag[t]) * weight[t] for t, n in want.items() if t in bag)
        size = sum(n * weight[t] for t, n in bag.items())
        s = shared / (size + 20) ** 0.4
        if s > score:
            best, score = i, s
    return [best]


def symbols(s: str) -> list[str]:
    """Base symbols of a formula: a letter, command or word with its accent, without indices."""
    s = re.sub(
        r"\\(?:left|right|bigl|bigr|sum|forall|quad|qquad|cdot|times|leq?|geq?|in|min|max)\b",
        " ",
        s,
    )
    s = re.sub(r"_\{(?:[^{}]|\{[^{}]*\})*\}|_\\?\w", " ", s)
    found = re.findall(
        r"\\(?:bar|hat|tilde|underline|overline)\s*\{?\\?[A-Za-z]+\}?|\\(?:text|mathrm|mathit)\{[^}]*\}|\\[A-Za-z]+|[A-Za-z]+",
        s,
    )
    return list(dict.fromkeys(f for f in found if f.strip("\\") not in STOP))


def definitions(answer: str, equation: str, used: set[int]) -> list[int]:
    """For every symbol of the equation, the first line whose first formula starts with it."""
    bs, out = blocks(answer), []
    for sym in symbols(equation):
        for near in (True, False):  # a definition starts with its symbol; else the first mention
            hit = None
            for i, b in enumerate(bs):
                if i in used or b.startswith("$$"):
                    continue
                first = re.search(r"\$([^$]+)\$|\\\((.+?)\\\)|`([^`]+)`", b)
                if not first or near != (len(b[: first.start()].strip(" |-*+#•")) < 4):
                    continue
                inside = [
                    symbols(p)
                    for p in re.split(r",|\\in\b|∈|=", next(g for g in first.groups() if g))
                ]
                if any(p[:1] == [sym] for p in inside):
                    hit = i
                    break
            if hit is not None:
                if hit not in out:
                    out.append(hit)
                break
    return sorted(out)[:MAX_LINES]


def _clean(block: str) -> str:
    b = re.sub(r"\\\\([()])", r"\\\1", block.strip())  # doubled backslashes of an answer
    if b.startswith("|"):
        b = " · ".join(c.strip() for c in b.strip("|").split("|") if c.strip())
    b = re.sub(r"^\s*(?:[-*+]|#+|\d+[.)])\s+", "", b)
    if len(b) > MAX_CHARS and not b.startswith("$$"):
        cut = b.rfind(" ", 0, MAX_CHARS)
        while b[:cut].count("$") % 2 and cut > 0:
            cut = b.rfind(" ", 0, cut)
        b = b[:cut] + " …"
    return b


def order(root: Path) -> list[str]:
    runs = sorted(
        json.loads((root / "audit" / "nonlinear_labels.json").read_text(encoding="utf-8"))["runs"]
    )
    random.Random(SEED).shuffle(runs)
    return runs


def page(no: int, total: int, graph: dict, answer: str) -> list[af.Chunk]:
    model = parse_reply(graph["call"]["response"]["content"])
    marked = [e for e in (*model.objective_functions, *model.constraints) if not e.Linear]
    out: list[af.Chunk] = []

    def box(q: str, opts: list[tuple[str, str]]) -> str:
        return r"\quad ".join(rf"\cb{{{q}.{v}}}\,{label}" for v, label in opts)

    out.append((
        rf"\hypertarget{{check{no}}}{{}}{{\sffamily\bfseries\large Check {no} of {total}}}"
        rf"\hfill\hyperlink{{answer{no}}}{{\sffamily\small\underline{{full answer (at the end)}}}}\par\medskip"
        r"{\renewcommand{\arraystretch}{1.9}\begin{tabular}{@{}p{33mm}@{\hspace{2mm}}>{\raggedright\arraybackslash}p{107mm}@{}}"
        rf"\textbf{{1}}\enspace Marked equation & "
        + box("nl", [("linear", "linear (parser error)"), ("nonlinear", "nonlinear")]) + r"\\"
        r"\textbf{2}\enspace If nonlinear: kind & " + box("kind", KINDS) + r"\\"
        r"\textbf{3}\enspace Unsure & " + box("unsure", [("yes", "unsure")])
        + r"\qquad note:\enspace\raisebox{-3mm}{\setlength{\fboxsep}{0pt}\mk{note}\fbox{\rule{0pt}{9mm}\rule{66mm}{0pt}}}"
        r"\end{tabular}}\par\medskip", None))  # fmt: skip
    out.append(
        (r"{\sffamily\bfseries Marked as nonlinear by the parser}\par\smallskip" + "\n", None)
    )
    abbr = {v.Number: v for v in model.variablesInModel}
    for e in marked:
        out.append((r"\noindent\textbullet\enspace " + af.esc(e.Name) + r":\quad ", None))
        code = "\\" not in e.equation and re.search(r"<=|>=|\*|sum_", e.equation)
        out.append((r"{\small\ttfamily " + af.esc(e.equation).replace(" ", r" \allowbreak{}").replace("*", r"*\allowbreak{}") + "}", None) if code
                   else af.formula(e.equation))  # fmt: skip
        out.append((r"\par\smallskip" + "\n", None))
    names = list(dict.fromkeys(i for e in marked for i in e.VariablesIncluded if i in abbr))
    out.append((r"{\small Decision variables in it, as read by the parser: ", None))
    for j, i in enumerate(names):
        out.append((", " if j else "", None))
        out.append(af.formula(abbr[i].Abbreviation))
        out.append((f"~({af.DOMAIN.get(abbr[i].Domain, abbr[i].Domain)})", None))
    out.append((r"}\par\medskip" + "\n", None))
    bs = blocks(answer)
    spots: list[int] = []
    for e in marked:
        for i in passages(answer, e.equation):
            before = (
                [i - 1] if i and bs[i].startswith("$$") and not bs[i - 1].startswith("$$") else []
            )
            spots += [k for k in (*before, i) if k not in spots]
    lines = []
    for e in marked:
        source = " ".join(bs[i] for i in passages(answer, e.equation))
        lines += [
            i for i in definitions(answer, source or e.equation, set(spots)) if i not in lines
        ]
    out.append((r"{\sffamily\bfseries In the answer}\par\smallskip" + "\n", None))
    for i in sorted(spots):
        out += [*af.answer_chunks(_clean(bs[i])), ("\n\\par\n", None)]
    if lines:
        out.append(
            (
                r"\medskip{\sffamily\bfseries Its symbols in the answer}\par\smallskip\begingroup\small"
                + "\n",
                None,
            )
        )
        for i in sorted(lines)[:MAX_LINES]:
            out += [
                (r"\noindent\textbullet\enspace ", None),
                *af.answer_chunks(_clean(bs[i])),
                ("\n\\par\n", None),
            ]
        out.append((r"\endgroup" + "\n", None))
    return out


INTRO = r"""\fancyhead[L]{\small\sffamily Paper 0 · linearity}
\begin{document}
{\sffamily\bfseries\Large 40 linearity checks}\par\bigskip
The parser marked at least one equation in each of these 40 answers as \textbf{nonlinear}. The paper
says that they were checked by hand. Each page is one answer.\par\medskip
\textbf{1} \enspace Is the marked equation, as it stands in the answer, linear or nonlinear in the
\emph{decision variables}? A parameter times a variable is linear. If several equations are
marked, tick \emph{nonlinear} as soon as one of them is.\par
\textbf{2} \enspace If it is nonlinear, tick the kind. With several kinds, tick all.\par\medskip
\begin{tabular}{@{}p{42mm}p{98mm}@{}}
binary × variable & a product in which all factors but one are binary\\
if-then & an indicator, an implication or a case distinction on variables\\
\textbar{}·\textbar{}, max, min & an absolute value, a maximum, a minimum or a positive part\\
cont × cont, ÷, \^{} & a product, quotient or power of continuous variables\\
\end{tabular}\par\medskip
\textbf{3} \enspace Tick \emph{unsure} if you want to discuss an answer. The note is optional.\par\medskip
Tick with one clear stroke inside the box. To correct a tick, fill the wrong box completely and
write the right answer in the note field. The labels that Claude proposed in October are not shown,
so your ticks are independent. The passages were found automatically. If one does not fit, follow the link to the
full answer. The full answers start after check 40.
\end{document}
"""


def build(root: Path, graphs: dict, runs: dict) -> None:
    import pymupdf

    ids = order(root)
    out = root / "audit" / "short"
    work = out / "work"
    work.mkdir(parents=True, exist_ok=True)
    pdf, _, _, _ = af.lualatex(work, "intro", af.PREAMBLE + INTRO)
    if pdf is None:
        raise SystemExit(f"the first page does not typeset ({work})")
    doc = pymupdf.open(pdf)
    boxes, first_answer, annex = {}, {}, pymupdf.open()
    for no, run_id in enumerate(ids, start=1):
        answer = runs[run_id]["final_answer"]
        head = HEAD.replace("NO", str(no), 1).replace("NTOTAL", str(len(ids)))
        # the links are set below, across the joined file: here they only mark the place
        p, missing, replaced, errors = af.render(work, f"check{no:02d}", head,
                                                 page(no, len(ids), graphs[run_id], answer))  # fmt: skip
        if p is None:
            raise SystemExit(f"check {no}: does not typeset")
        d = pymupdf.open(p)
        boxes[str(no)] = {"run_id": run_id, "page": len(doc),
                          "boxes": {k: v["rect"] for k, v in af.positions(work / f"check{no:02d}.pos").items()}}  # fmt: skip
        doc.insert_pdf(d)
        full = head.replace("Check", "Full answer to check")
        title = (
            rf"{{\sffamily\bfseries\large Full answer to check {no}}}\hfill{{\sffamily\small\underline{{back to the check}}}}\par\medskip"
            + "\n"
        )
        a, _, _, _ = af.render(
            work, f"answer{no:02d}", full, [(title, None), *af.answer_chunks(answer)]
        )
        if a is None:
            a, _, _, _ = af.render(
                work, f"answer{no:02d}", full, [(title, None), *af.source_chunks(answer)]
            )
        first_answer[no] = len(annex)
        annex.insert_pdf(pymupdf.open(a))
        print(f"check {no:2d}: {len(d)} page(s), formulas as written {replaced}, missing characters "
              f"{len(missing)}{', errors in the text' if errors else ''}", flush=True)  # fmt: skip
    base = len(doc)
    doc.insert_pdf(annex)
    for no in first_answer:
        there, here = base + first_answer[no], boxes[str(no)]["page"]
        for source, words, target in (
            (here, "full answer (at the end)", there),
            (there, "back to the check", here),
        ):
            for rect in doc[source].search_for(words)[:1]:
                doc[source].insert_link({"kind": pymupdf.LINK_GOTO, "from": pymupdf.Rect(rect.x0 - 8, rect.y0 - 8, rect.x1 + 8, rect.y1 + 8),
                                         "page": target, "to": pymupdf.Point(0, 0)})  # fmt: skip
    doc.set_toc([[1, "Checks", 2]] + [[2, f"Check {n}", boxes[str(n)]["page"] + 1] for n in first_answer]
                + [[1, "Full answers", base + 1]] + [[2, f"Answer {n}", base + p + 1] for n, p in first_answer.items()])  # fmt: skip
    doc.set_metadata({"title": "Paper 0: 40 linearity checks"})
    doc.save(out / f"{NAME}.pdf", garbage=3, deflate=True)
    (out / "boxes.json").write_text(
        json.dumps(boxes, indent=1) + "\n", encoding="utf-8", newline="\n"
    )
    print(f"{NAME}.pdf: {len(doc)} pages, checks on pages 2 to {base}")


def send(root: Path) -> None:
    subprocess.run([af.RMAPI, "mkdir", REMOTE], capture_output=True, timeout=180)
    r = subprocess.run([af.RMAPI, "put", str(root / "audit" / "short" / f"{NAME}.pdf"), REMOTE],
                       capture_output=True, text=True, timeout=300)  # fmt: skip
    print("sent" if r.returncode == 0 else (r.stderr or r.stdout).strip())


def read(root: Path) -> None:
    import pymupdf

    out = root / "audit" / "short"
    boxes = json.loads((out / "boxes.json").read_text(encoding="utf-8"))
    proposed = json.loads((root / "audit" / "nonlinear_labels.json").read_text(encoding="utf-8"))[
        "runs"
    ]
    with tempfile.TemporaryDirectory() as td:
        subprocess.run(
            [af.RMAPI, "geta", f"{REMOTE}/{NAME}"], cwd=td, capture_output=True, timeout=300
        )
        pdfs = list(Path(td).glob("*.pdf"))
        if not pdfs:
            print("no annotated copy yet")
            return
        annotated = out / f"{NAME} annotated.pdf"
        shutil.move(str(pdfs[0]), annotated)
    doc, blank = pymupdf.open(annotated), pymupdf.open(out / f"{NAME}.pdf")
    where = {m.group(1): i for i, p in enumerate(doc)
             if (m := re.match(r"\s*Check (\d+) of \d+", p.get_text()))}  # fmt: skip
    marks, agree = {}, Counter()
    for no, b in boxes.items():
        if no not in where:
            print(f"check {no}: page not found")
            continue
        page_, blank_ = doc[where[no]], blank[b["page"]]
        ticks, doubtful = {}, []
        for ident, rect in b["boxes"].items():
            share = af.ink(page_, rect) - af.ink(blank_, rect)
            if ident == "note":
                note = share > af.NOTE_INK
            elif share >= af.TICK:
                q, v = ident.split(".", 1)
                ticks.setdefault(q, []).append(v)
            elif share > af.EMPTY:
                doubtful.append(ident)
        if not ticks and not doubtful:
            continue
        mine = proposed[b["run_id"]]["class"]
        verdict = ticks.get("nl", [])
        same = len(verdict) == 1 and (verdict == ["linear"]) == (mine == "parser")
        agree["verdict"] += same
        agree["kind"] += same and (mine == "parser" or mine in ticks.get("kind", []))
        agree["n"] += 1
        marks[no] = {"run_id": b["run_id"], "ticks": ticks, "note": note, "doubtful": doubtful,
                     "proposed": mine, "same_verdict": same}  # fmt: skip
        if note or doubtful or not same or len(verdict) != 1:
            page_.get_pixmap(dpi=110).save(out / f"look_{int(no):02d}.png")
    (out / "marks.json").write_text(
        json.dumps(marks, indent=1) + "\n", encoding="utf-8", newline="\n"
    )
    print(dict(agree))


def main() -> int:
    if len(sys.argv) != 2 or sys.argv[1] not in ("build", "send", "read"):
        print(__doc__)
        return 2
    spec = load_study("studies/paper0_2026/study.toml")
    if sys.argv[1] == "build":
        _, graphs, runs = af.load(spec.root, list(spec.models))
        build(spec.root, graphs, runs)
    else:
        {"send": send, "read": read}[sys.argv[1]](spec.root)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
