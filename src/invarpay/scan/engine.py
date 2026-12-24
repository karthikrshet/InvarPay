"""
Python is read as a syntax tree. JavaScript and TypeScript are read as text, with comments taken
out, so fewer rules apply there, and they are less sure.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from invarpay import __version__
from invarpay.scan.rules import RULES

PYTHON = {".py"}
SCRIPT = {".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx"}
SKIP = {
    ".git", ".next", ".tox", ".venv", "__pycache__", "build", "coverage", "dist", "node_modules",
    "site-packages", "vendor", "venv",
}  # fmt: skip
MAX_BYTES = 1_000_000

_MOVES = re.compile(
    r"(^|\.)(charge|refund|payout|(create|initiate|make|start|issue)_(payment|charge|refund|payout)"
    r"|(charges|refunds|payments|payouts)\.create)$"
)
_LOST = re.compile(
    r"timeout|connection|network|requestexception|requesterror|httperror|answerlost|^exception$",
    re.I,
)
_MONEY = re.compile(r"(^|_)(amount|price|total|subtotal|fee|tax|cost|balance|rupees)($|_)", re.I)
_KEY = re.compile(
    r"idempot|receipt|request_id|reference|unique|\bkey\b|refund\.id|refund_id|payment\.id", re.I
)
_SOME_AMOUNT = re.compile(r"amount|price|total|paise|cents|\d{2,}", re.I)
_VERIFY = re.compile(
    r"verif|compare_digest|construct_event|validate.*signature|check_signature", re.I
)
_SIGNATURE = re.compile(r"signature|hmac|(^|_)sig(_|$)", re.I)
_INPUT = re.compile(r"^(req|request|raw|body|event|payload|data|webhook|signature)", re.I)
_CARD = re.compile(r"(^|_)(cvv|cvc|card_?number|pan|card_no)($|_)", re.I)
_SECRET_NAME = re.compile(r"(secret|password|passwd|api_?key|private_?key|access_?token)", re.I)
_SECRET = re.compile(
    r"rzp_live_[A-Za-z0-9]{8,}|sk_live_[A-Za-z0-9]{8,}|whsec_[A-Za-z0-9]{16,}|AKIA[A-Z0-9]{16}"
    r"|-----BEGIN (?:RSA |EC )?PRIVATE KEY-----"
)
_HARMLESS = re.compile(
    r"example|change.?me|your|placeholder|dummy|xxx|<|\{|\$|test|fake|sandbox", re.I
)
_IGNORE = re.compile(r"invarpay:\s*ignore\[([A-Z0-9, ]+)\]\s*(\S.*)?")


@dataclass(frozen=True)
class Finding:
    rule: str
    path: str
    line: int
    code: str

    def as_dict(self) -> dict[str, Any]:
        rule = RULES[self.rule]
        return {"rule": self.rule, "path": self.path, "line": self.line, "code": self.code,
                "title": rule.title, "why": rule.why, "fix": rule.fix}  # fmt: skip


def _name(node: ast.AST) -> str:
    if isinstance(node, ast.Call):
        return _name(node.func)
    if isinstance(node, ast.Attribute):
        return f"{_name(node.value)}.{node.attr}".lstrip(".")
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Subscript):
        key = node.slice
        inner = str(key.value) if isinstance(key, ast.Constant) else ""
        return f"{_name(node.value)}.{inner}".lstrip(".")
    return ""


def _last(node: ast.AST) -> str:
    return _name(node).rsplit(".", 1)[-1]


def _calls(node: ast.AST) -> Iterator[ast.Call]:
    return (child for child in ast.walk(node) if isinstance(child, ast.Call))


def _moves_money(node: ast.AST) -> list[ast.Call]:
    return [call for call in _calls(node) if _MOVES.search(_name(call))]


class _Python:
    def __init__(self, tree: ast.Module, source: str) -> None:
        self.found: set[tuple[str, int]] = set()
        self.source = source
        self._visit(tree, in_loop=False)

    def add(self, rule: str, node: ast.AST) -> None:
        self.found.add((rule, getattr(node, "lineno", 1)))

    def _visit(self, node: ast.AST, *, in_loop: bool) -> None:
        if isinstance(node, ast.Try):
            self._try(node, in_loop)
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            self._function(node)
            in_loop = False
        elif isinstance(node, ast.Compare):
            self._compare(node)
        elif isinstance(node, ast.Call):
            self._call(node)
        elif isinstance(node, ast.Assign | ast.AnnAssign) and node.value is not None:
            targets: list[ast.expr] = (
                list(node.targets) if isinstance(node, ast.Assign) else [node.target]
            )
            self._assign(targets, node.value)
        if isinstance(node, ast.For | ast.While | ast.AsyncFor):
            in_loop = True
        for child in ast.iter_child_nodes(node):
            self._visit(child, in_loop=in_loop)

    def _try(self, node: ast.Try, in_loop: bool) -> None:
        if not any(_moves_money(part) for part in node.body):
            return
        for handler in node.handlers:
            kinds = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
            if not any(kind is None or _LOST.search(_last(kind)) for kind in kinds):
                continue
            again = any(_moves_money(part) for part in handler.body)
            leaves = any(
                isinstance(child, ast.Return | ast.Raise | ast.Break)
                for part in handler.body
                for child in ast.walk(part)
            )
            if again or (in_loop and not leaves):
                self.add("PAY001", handler)
            for part in handler.body:
                for child in ast.walk(part):
                    if (
                        isinstance(child, ast.Constant)
                        and isinstance(child.value, str)
                        and child.value.lower() in ("failed", "failure", "payment_failed")
                    ):
                        self.add("PAY002", child)

    def _function(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        route = " ".join(ast.unparse(d) for d in node.decorator_list).lower()
        handles = re.search(r"\.(post|route|api_route)\(.*webhook", route) or re.search(
            r"^((on|handle|process|receive)_)?(\w+_)?webhook(_handler)?$", node.name.lower()
        )
        if not handles or re.match(
            r"(test|generate|create|send|check|list|build|make)_", node.name
        ):
            return
        if not any(_INPUT.search(a.arg) for a in [*node.args.args, *node.args.kwonlyargs]):
            return
        body = "\n".join(ast.unparse(part) for part in node.body)
        reads = re.search(r"json|loads|\bbody\b|payload|\.data\b", body)
        if not reads:
            return
        # Handing the signature on to another function counts as checking it
        checks = any(_VERIFY.search(_name(call)) for call in _calls(node)) or any(
            "signature" in ast.unparse(a).lower()
            for call in _calls(node)
            for a in [*call.args, *[k.value for k in call.keywords]]
        )
        if not checks:
            self.add("PAY003", node)
        captured = any(
            isinstance(c, ast.Constant) and isinstance(c.value, str) and "captured" in c.value
            for c in ast.walk(node)
        )
        if captured and "amount" not in body:
            self.add("PAY010", node)

    def _compare(self, node: ast.Compare) -> None:
        if not any(isinstance(op, ast.Eq | ast.NotEq) for op in node.ops):
            return
        sides = [node.left, *node.comparators]
        if any(isinstance(side, ast.Constant) for side in sides):
            return
        if any(
            _SIGNATURE.search(_last(side))
            or (_last(side) in ("hexdigest", "digest") and "hmac" in ast.unparse(side))
            for side in sides
        ):
            self.add("PAY004", node)

    def _call(self, node: ast.Call) -> None:
        name = _name(node)
        last = name.rsplit(".", 1)[-1]
        if name in ("hmac.new", "new") or re.search(r"verify.*signature", name, re.I):
            for argument in node.args:
                if any(_last(call) in ("dumps", "json") for call in _calls(argument)):
                    self.add("PAY005", node)
        if last in ("int", "round") and node.args:
            inner = node.args[0]
            if (
                isinstance(inner, ast.BinOp)
                and isinstance(inner.op, ast.Mult)
                and any(
                    isinstance(s, ast.Constant) and s.value == 100
                    for s in (inner.left, inner.right)
                )
                and not any(_last(call) == "Decimal" for call in _calls(inner))
            ):
                self.add("PAY006", node)
        if last == "float" and node.args and _MONEY.search(_last(node.args[0])):
            self.add("PAY006", node)
        if _MOVES.search(name) and (node.args or node.keywords):
            text = " ".join(ast.unparse(a) for a in node.args) + " ".join(
                f"{k.arg} {ast.unparse(k.value)}" for k in node.keywords
            )
            if _SOME_AMOUNT.search(text) and not _KEY.search(text):
                self.add("PAY007", node)
        if last in ("print", "debug", "info", "warning", "error", "exception", "critical", "log"):
            for argument in node.args:
                for child in ast.walk(argument):
                    if isinstance(child, ast.Name | ast.Attribute | ast.Subscript) and _CARD.search(
                        _last(child)
                    ):
                        self.add("PAY009", node)

    def _assign(self, targets: list[ast.expr], value: ast.expr) -> None:
        for target in targets:
            name = _last(target)
            if isinstance(value, ast.Constant):
                if isinstance(value.value, float) and _MONEY.search(name):
                    self.add("PAY006", value)
                if isinstance(value.value, str) and _is_secret(name, value.value):
                    self.add("PAY008", value)


def _is_secret(name: str, value: str) -> bool:
    if _SECRET.search(value):
        return True
    return bool(
        _SECRET_NAME.search(name)
        and re.fullmatch(r"[A-Za-z0-9_\-+/=]{12,}", value)
        and re.search(r"\d", value)
        and re.search(r"[A-Za-z]", value)
        and not _HARMLESS.search(value)
    )


def _without_comments(source: str) -> str:
    """Blank out the comments of JavaScript, and keep strings and line numbers."""
    pattern = re.compile(
        r"""("(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|`(?:\\.|[^`\\])*`)|//[^\n]*|/\*.*?\*/""", re.S
    )
    return pattern.sub(lambda m: m.group(1) or re.sub(r"[^\n]", " ", m.group()), source)


def _script(source: str) -> set[tuple[str, int]]:
    text = _without_comments(source)
    found: set[tuple[str, int]] = set()

    def add(rule: str, place: int) -> None:
        found.add((rule, text.count("\n", 0, place) + 1))

    for match in re.finditer(
        r"\b\w*(?:signature|digest)\w*\s*(?:===?|!==?)\s*[\w.]+"
        r"|[\w.]+\s*(?:===?|!==?)\s*\w*(?:signature|digest)\w*\b",
        text,
        re.I,
    ):
        if not re.search(r"undefined|null|typeof|true|false", match.group()):
            add("PAY004", match.start())
    for match in re.finditer(
        r"(?:update|validateWebhookSignature|verify\w*)\(\s*JSON\.stringify", text
    ):
        add("PAY005", match.start())
    for match in re.finditer(r"(?:parseInt|Math\.(?:floor|trunc))\([^()\n]*\*\s*100\s*\)", text):
        add("PAY006", match.start())
    for match in re.finditer(
        r"(Math\.round\(\s*)?(?:parseFloat|Number)\([^()\n]*\)\s*\*\s*100\b", text
    ):
        if not match.group(1):
            add("PAY006", match.start())
    for match in re.finditer(r"([\w$]+)\s*[:=]\s*([\"'`])([^\"'`\n]+)\2", text):
        if _is_secret(match.group(1), match.group(3)):
            add("PAY008", match.start())
    for match in re.finditer(r"console\.\w+\(([^\n]*)\)", text):
        code = re.sub(r"\"[^\"\n]*\"|'[^'\n]*'", "", match.group(1))
        if re.search(r"\b(?:cvv|cvc|cardNumber|card_number)\b", code):
            add("PAY009", match.start())
    route = re.search(r"\.(?:post|all)\(\s*[\"'`][^\"'`]*webhook|function\s+\w*webhook", text, re.I)
    if not re.search(r"\breq(?:uest)?\.(?:body|rawBody|json|text)\b", text):
        route = None
    if route and not re.search(
        r"validateWebhookSignature|timingSafeEqual|constructEvent|createHmac|verify\w*\(", text
    ):
        add("PAY003", route.start())
    if route and "payment.captured" in text and "amount" not in text:
        add("PAY010", text.index("payment.captured"))
    return found


def scan_text(source: str, path: str = "code.py") -> list[Finding]:
    """Scan one file. Raises SyntaxError if it is Python that cannot be read."""
    if Path(path).suffix.lower() in SCRIPT:
        found: Iterable[tuple[str, int]] = _script(source)
    else:
        found = _Python(ast.parse(source), source).found
    lines = source.splitlines()
    result = []
    for rule, number in sorted(found, key=lambda item: (item[1], item[0])):
        line = lines[number - 1] if 0 < number <= len(lines) else ""
        above = lines[number - 2] if number >= 2 else ""
        ignored = _IGNORE.search(line) or (
            _IGNORE.search(above) if above.strip()[:1] in "#/" else None
        )
        # An exception needs a reason, or it does not count
        if ignored and rule in ignored.group(1) and ignored.group(2):
            continue
        shown = "(a secret, not shown)" if rule == "PAY008" else line.strip()[:160]
        result.append(Finding(rule, path, number, shown))
    return result


def scan_path(root: Path) -> tuple[list[Finding], int, list[str]]:
    """Returns the findings, the number of files that were read, and what could not be read."""
    if not root.exists():
        raise FileNotFoundError(f"There is no {root}")
    files = [root] if root.is_file() else sorted(root.rglob("*"))
    findings: list[Finding] = []
    unread: list[str] = []
    count = 0
    base = root.parent if root.is_file() else root
    for file in files:
        parts = file.relative_to(base).parts
        if SKIP & set(parts) or file.suffix.lower() not in PYTHON | SCRIPT:
            continue
        if file.is_symlink() or not file.is_file():
            continue
        name = "/".join(parts)
        try:
            if file.stat().st_size > MAX_BYTES:
                raise ValueError("larger than 1 MB")
            findings += scan_text(file.read_text(encoding="utf-8"), name)
            count += 1
        except (OSError, SyntaxError, ValueError, RecursionError) as error:
            unread.append(f"{name}: {error}")
    return findings, count, unread


def to_sarif(findings: list[Finding]) -> dict[str, Any]:
    """The format in which GitHub shows findings next to the code."""
    return {
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "version": "2.1.0",
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": "InvarPay",
                        "version": __version__,
                        "informationUri": "https://github.com/karthikrshet/InvarPay",
                        "rules": [
                            {
                                "id": rule.id,
                                "name": rule.title,
                                "shortDescription": {"text": rule.title},
                                "fullDescription": {"text": rule.why},
                                "help": {"text": rule.fix},
                            }
                            for rule in RULES.values()
                        ],
                    }
                },
                "results": [
                    {
                        "ruleId": f.rule,
                        "level": "error",
                        "message": {"text": f"{RULES[f.rule].title}. {RULES[f.rule].fix}"},
                        "locations": [
                            {
                                "physicalLocation": {
                                    "artifactLocation": {"uri": f.path},
                                    "region": {"startLine": f.line},
                                }
                            }
                        ],
                    }
                    for f in findings
                ],
            }
        ],
    }
