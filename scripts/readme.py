"""
Writes the parts of the documents that the program knows better than a person.

`python scripts/readme.py` measures again and writes. With `--check` it only compares, and CI fails
if a number in the README is not what the code does. `--quick` leaves out the storm.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Callable
from pathlib import Path

from invarpay import gate
from invarpay.lab.bench import BAD_BRAINS, examine, selftest
from invarpay.lab.stories import STORIES, tell
from invarpay.lab.storm import storm
from invarpay.mcp_server import TOOLS
from invarpay.office import SCOPES
from invarpay.scan.rules import RULES

ROOT = Path(__file__).parents[1]
RUNS = 200


def table(head: str, rows: list[list[str]]) -> str:
    names = head.split(" | ")
    line = "|".join(" ---: " if name.startswith(">") else " --- " for name in names)
    lines = ["| " + " | ".join(name.lstrip(">") for name in names) + " |", f"|{line}|"]
    return "\n".join(lines + ["| " + " | ".join(row) + " |" for row in rows])


def stories() -> str:
    rows = []
    for told in map(tell, STORIES):
        assert not told["invarpay_wrong"], told
        wrong = told["usual_wrong"]
        rows.append([told["title"], wrong[0] if wrong else "Nothing, it has no AI", "to the paisa"])
    return table("What goes wrong | How the usual code ends | InvarPay's books", rows)


def storms() -> str:
    r = storm(RUNS, 1)
    assert r["passed"], r["bad_seeds"]
    rows = [
        ["Storms with something wrong at the end", str(r["usual_wrong_runs"]), "0"],
        ["Orders charged twice", str(r["usual_charged_twice"]), "0"],
        ["Books and gateway differ by", r["usual_off_by_text"], "₹0.00"],
    ]
    return table(f"{r['runs']} storms, {r['orders']} orders | >Usual code | >InvarPay", rows)


def bench() -> str:
    rows = []
    for brain in BAD_BRAINS:
        r = examine(brain)
        rows.append(
            [r["about"], str(r["rejected_reports"]), str(r["stopped_by_gate"]), str(r["harm"])]
        )
    situations = f"of {r['situations']}"
    head = f"The AI | >Reports thrown away, {situations} | >Stopped by the gate, {situations}"
    return table(f"{head} | >Harm done", rows)


def gate_rules() -> str:
    what = {
        "known-action": "The action is one of check, retry, refund, review or nothing",
        "unknown-is-not-failed": "No second charge while nobody knows how the first one ended",
        "still-running": "No second charge while the bank is still working on one",
        "already-paid": "No charge for an order that is paid",
        "not-more-than-is-left": "No refund above what arrived, minus refunds, minus refunds on "
        "their way",
        "not-done-yet": "Nobody may call an order done while its money is not",
        "ai-only-what-is-owed": "An AI may only propose to give back what the books call owed",
    }
    assert set(what) == set(gate.RULES)
    counts = selftest()["without"]
    rows = [[f"`{name}`", what[name], str(counts[name])] for name in gate.RULES]
    return table("Rule | What it keeps | >Harmful wishes that get through without it", rows)


def scan_rules() -> str:
    return "\n\n".join(
        f"### {rule.id}: {rule.title}\n\n{rule.why} {rule.fix}\n\n"
        f"```python\n# found\n{rule.bad.strip()}\n```\n\n"
        f"```python\n# fine\n{rule.good.strip()}\n```"
        for rule in RULES.values()
    )


def tools() -> str:
    return table("Tool | What it does", [[f"`{t['name']}`", t["description"]] for t in TOOLS])


def permissions() -> str:
    return table("Permission | What it allows", [[f"`{k}`", v] for k, v in SCOPES.items()])


BLOCKS: dict[str, Callable[[], str]] = {
    "stories": stories,
    "storms": storms,
    "bench": bench,
    "gate": gate_rules,
    "scanner": scan_rules,
    "tools": tools,
    "permissions": permissions,
}


def main(check: bool, quick: bool) -> int:
    wrong = 0
    for path in [ROOT / "README.md", *sorted((ROOT / "docs").glob("*.md"))]:
        text = path.read_text("utf-8")
        for name in re.findall(r"<!-- measured: (\w+) -->", text):
            if quick and name == "storms":
                continue
            start, end = f"<!-- measured: {name} -->\n", "\n<!-- /measured -->"
            before, rest = text.split(start, 1)
            old, after = rest.split(end, 1)
            new = BLOCKS[name]()
            if old != new:
                wrong += 1
                print(f"{path.name}: “{name}” is not what the code does", file=sys.stderr)
                if check:
                    print(new, file=sys.stderr)
            text = before + start + new + end + after
        if not check:
            path.write_text(text, "utf-8")
    return 1 if check and wrong else 0


if __name__ == "__main__":
    sys.exit(main("--check" in sys.argv, "--quick" in sys.argv))
