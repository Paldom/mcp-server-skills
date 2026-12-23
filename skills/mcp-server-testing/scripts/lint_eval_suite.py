#!/usr/bin/env python3
"""Lint an MCP agent-eval suite (XML <evaluation> or JSON list of qa pairs).

Usage:
    python3 lint_eval_suite.py SUITE_FILE [--min 10]
    python3 lint_eval_suite.py --self-test

Checks:
  E parseable; >= --min qa pairs (default 10)
  E every question and answer non-empty
  E no duplicate questions or answers (duplicate answers let one lucky guess
    score twice; vary answer modalities)
  E answer leaked verbatim inside its own question
  W instability words in questions (current, latest, today, now, this week/
    month/year, how many ... are there) - answers must be historically stable
  W question lacks a declared answer format ("Answer format:", "format:",
    "True or False", "YYYY")
  W answer looks like a list/JSON (single string-comparable values only)
  W one closed answer (True/False, Yes/No, a listed option) covers over half the
    suite - always guessing it would score that share
A closed answer may repeat and may appear in its question's list of options.
Exit 0 = no error, 1 = at least one E, 2 = bad arguments.
"""

import argparse
import json
import re
import sys
import tempfile
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path

UNSTABLE = re.compile(
    r"\b(current(ly)?|latest|today|right now|as of now|this (week|month|year)|how many .* are there)\b",
    re.I,
)
FORMAT_HINT = re.compile(
    r"(answer format|format:|true or false|yes or no|YYYY|\bMM\b|\bDD\b)", re.I
)
OPTIONS = re.compile(r"(?:answer format|format:)(.*(?:\bone of\b|\bor\b).*)", re.I | re.S)


def load_pairs(path: Path) -> list[tuple[str, str]]:
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    if path.suffix.lower() == ".json" or text.lstrip().startswith(("[", "{")):
        data = json.loads(text)
        items = data if isinstance(data, list) else data.get("qa_pairs") or data.get("cases") or []
        if not all(isinstance(i, dict) for i in items):
            raise ValueError("every qa pair must be an object with question and answer")
        return [(str(i.get("question", "")), str(i.get("answer", ""))) for i in items]
    root = ET.fromstring(text)  # noqa: S314 - parses a local file the caller supplies; defusedxml would add a runtime dependency a skill must not have
    return [
        ((p.findtext("question") or "").strip(), (p.findtext("answer") or "").strip())
        for p in root.iter("qa_pair")
    ]


def is_closed(question: str, answer: str) -> bool:
    """True when the answer is one of a few options the question itself has to name."""
    options = OPTIONS.search(question)
    return answer in {"true", "false", "yes", "no"} or bool(
        options and re.search(rf"\b{re.escape(answer)}\b", options.group(1))
    )


def lint(pairs: list[tuple[str, str]], min_n: int) -> tuple[list[str], list[str]]:
    errors, warnings = [], []
    if len(pairs) < min_n:
        errors.append(f"only {len(pairs)} qa pair(s); need >= {min_n}")
    seen_q, seen_a, closed = {}, {}, Counter()
    for n, (q, a) in enumerate(pairs, 1):
        tag = f"qa#{n}"
        if not q.strip():
            errors.append(f"{tag}: empty question")
            continue
        if not a.strip():
            errors.append(f"{tag}: empty answer")
            continue
        qn, an = " ".join(q.split()).lower(), " ".join(a.split()).lower()
        if qn in seen_q:
            errors.append(f"{tag}: duplicate of qa#{seen_q[qn]}")
        seen_q.setdefault(qn, n)
        if is_closed(qn, an):
            closed[an] += 1
        else:
            if an in seen_a:
                errors.append(
                    f"{tag}: duplicate answer of qa#{seen_a[an]} ({a!r}) - vary answer modalities"
                )
            seen_a.setdefault(an, n)
            if len(an) > 3 and an in qn:
                errors.append(f"{tag}: answer appears verbatim in the question")
        m = UNSTABLE.search(q)
        if m:
            warnings.append(
                f"{tag}: unstable phrasing {m.group(0)!r} - pin a historical window instead"
            )
        if not FORMAT_HINT.search(q):
            warnings.append(
                f"{tag}: no declared answer format (add e.g. 'Answer format: YYYY-MM-DD')"
            )
        if a.strip().startswith(("[", "{")) or ("," in a and len(a) > 40):
            warnings.append(
                f"{tag}: answer looks like a list/structure - use one string-comparable value"
            )
    for answer, count in closed.items():
        if count > 1 and count * 2 > len(pairs):
            warnings.append(f"{count} of {len(pairs)} answers are {answer!r} - balance the options")
    return errors, warnings


def self_test() -> None:
    boolean = "Did the {} retro blame the cache? Answer format: True or False."
    pairs = [(boolean.format("May"), "True"), (boolean.format("June"), "False")]
    assert lint(pairs, 2) == ([], []), "a True/False question names its own answer"
    assert lint([*pairs, (boolean.format("July"), "True")], 3)[1] == [
        "2 of 3 answers are 'true' - balance the options"
    ]
    leak = [
        ("Which month did Alice Smith join? Answer format: a name, e.g. Alice Smith", "Alice Smith")
    ]
    assert "verbatim" in lint(leak, 1)[0][0]
    dup = [
        ("Who wrote A? Answer format: name", "Bo Li"),
        ("Who wrote B? Answer format: name", "Bo Li"),
    ]
    assert "duplicate answer" in lint(dup, 2)[0][0]
    assert lint([("How many tickets are there today?", "4")], 1)[1]
    with tempfile.TemporaryDirectory() as tmp:
        bad = Path(tmp) / "süite 1.json"
        bad.write_text('["not an object"]', encoding="utf-8")
        assert main([str(bad)]) == 1
        bad.write_text("<evaluation><qa_pair>", encoding="utf-8")
        assert main([str(bad.rename(bad.with_suffix(".xml")))]) == 1
    print("self-test ok")


def main(argv: list[str]) -> int:
    if argv == ["--self-test"]:
        self_test()
        return 0
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("suite", type=Path)
    ap.add_argument("--min", type=int, default=10)
    args = ap.parse_args(argv)
    try:
        pairs = load_pairs(args.suite)
    except (OSError, ValueError, AttributeError, ET.ParseError) as e:
        print(f"ERROR unparseable suite: {e}")
        return 1
    errors, warnings = lint(pairs, args.min)
    for w in warnings:
        print(f"WARN  {w}")
    for e in errors:
        print(f"ERROR {e}")
    print(
        f"{'FAIL' if errors else 'OK'}: {len(errors)} error(s), {len(warnings)} warning(s), {len(pairs)} pair(s)"
    )
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
