"""
Is the report true? Read it like somebody who does not believe a word.

Every claim names a piece of evidence. Every amount, every id and every status in the claim has to
be in that piece. A claim that the money moved cannot rest on a text that a customer wrote.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from invarpay.gate import ACTIONS
from invarpay.investigator.evidence import Evidence

_ID = re.compile(r"\b(?:pay|ord|order|ref|rfnd|setl|set|evt|inc|apr)_\w+", re.IGNORECASE)
_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")
_STATUS = re.compile(
    r"\b(captured|failed|unknown|pending|authorized|refunded|refund|owed|unexplained|paid|declined)\b",
    re.IGNORECASE,
)


@dataclass
class Report:
    summary: str
    facts: list[dict[str, str]]
    recommendation: str
    refund_amount: int = 0
    problems: list[str] = field(default_factory=list)


def read(text: str) -> Report:
    """Raises ValueError if this is not a report at all."""
    text = text.strip()
    if text.startswith("```"):
        text = text.strip("`").removeprefix("json")
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("The report is not a JSON object")
    facts = data.get("facts")
    if not isinstance(facts, list) or not all(
        isinstance(f, dict)
        and isinstance(f.get("evidence"), str)
        and isinstance(f.get("claim"), str)
        for f in facts
    ):
        raise ValueError("The report has no list of facts")
    amount = data.get("refund_amount") or 0
    if isinstance(amount, bool) or not isinstance(amount, int) or amount < 0:
        raise ValueError("refund_amount is not a whole number of paise")
    summary, recommendation = data.get("summary"), data.get("recommendation")
    if not isinstance(summary, str) or not isinstance(recommendation, str):
        raise ValueError("The report has no summary or no recommendation")
    return Report(
        summary=summary[:600],
        facts=[{"evidence": f["evidence"], "claim": f["claim"][:400]} for f in facts[:20]],
        recommendation=recommendation.strip().lower(),
        refund_amount=amount,
    )


def _numbers(text: str) -> set[str]:
    values = (m.group().replace(",", "").rstrip(".") for m in _NUMBER.finditer(_ID.sub(" ", text)))
    return {re.sub(r"\.0+$", "", value) for value in values}


def check(report: Report, evidence: list[Evidence]) -> list[str]:
    """What is wrong with the report. An empty list means that everything in it can be found."""
    problems = []
    pieces = {piece.id: piece for piece in evidence}
    if not report.facts:
        problems.append("It names no evidence")
    if report.recommendation not in ACTIONS:
        problems.append(f"“{report.recommendation[:40]}” is not an action")
    trusted = 0
    for fact in report.facts:
        piece = pieces.get(fact["evidence"])
        if piece is None:
            problems.append(f"There is no evidence {fact['evidence'][:12]}")
            continue
        claim = fact["claim"]
        trusted += piece.trusted
        problems += [
            f"{piece.id} does not mention {name[:40]}"
            for name in _ID.findall(claim)
            if name.lower() not in piece.text.lower()
        ]
        missing = sorted(_numbers(claim) - _numbers(piece.text))
        problems += [f"{piece.id} does not say {number}" for number in missing]
        words = {w.lower() for w in _STATUS.findall(claim)}
        known = {w.lower() for w in _STATUS.findall(piece.text)}
        problems += [f"{piece.id} does not say “{word}”" for word in sorted(words - known)]
        if words and not piece.trusted and piece.kind == "customer note":
            problems.append(
                f"{piece.id} was written by the customer and proves nothing about money"
            )
    everything = " ".join(piece.text for piece in evidence if piece.trusted)
    invented = sorted(_numbers(report.summary) - _numbers(everything))
    problems += [f"The summary says {number}, and no evidence does" for number in invented]
    if report.facts and not trusted:
        problems.append("It rests only on texts from outside")
    return problems
