"""The documents are part of the program: their links, commands, settings and tables are tested."""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path
from typing import Any

import pytest
import typer

from invarpay import cli, config
from invarpay.api.routes import router

ROOT = Path(__file__).parents[1]
DOCS = [*sorted(ROOT.glob("*.md")), *sorted((ROOT / "docs").glob("*.md"))]
ids = [str(path.relative_to(ROOT)) for path in DOCS]


def _script() -> Any:
    spec = importlib.util.spec_from_file_location("readme", ROOT / "scripts" / "readme.py")
    assert spec
    assert spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _blocks(path: Path, *languages: str) -> list[str]:
    found = re.findall(r"^```(\w+)\n(.*?)^```", path.read_text("utf-8"), re.M | re.S)
    return [body for language, body in found if language in languages]


@pytest.mark.parametrize("path", DOCS, ids=ids)
def test_links_lead_somewhere(path: Path) -> None:
    text = re.sub(r"```.*?```", "", path.read_text("utf-8"), flags=re.S)
    for target in re.findall(r"\]\(([^)#\s]+)[^)]*\)", text):
        if not target.startswith(("http", "mailto")):
            assert (path.parent / target).exists(), target


def test_the_commands_exist_with_their_options() -> None:
    app = typer.main.get_command(cli.app)
    seen = set()
    for path in DOCS:
        inline = re.findall(r"`([^`\n]+)`", path.read_text("utf-8"))
        for line in "\n".join([*_blocks(path, "bash"), *inline]).splitlines():
            match = re.search(r"(?<![/\w.-])invarpay (\w+)(.*?)(?:#|$)", line)
            if not match or "docker" in line:
                continue
            name, rest = match.groups()
            command = app.commands[name]  # type: ignore[attr-defined]
            known = {option for param in command.params for option in param.opts}
            known |= {option for param in command.params for option in param.secondary_opts}
            for option in re.findall(r"--[a-z-]+", rest):
                assert option in known, line
            seen.add(name)
    assert {"demo", "storm", "scan", "match", "proof", "bench", "serve"} <= seen


def test_the_settings_are_the_ones_that_are_read() -> None:
    source = Path(config.__file__).read_text("utf-8")
    read = set(re.findall(r"(?:env|_flag|_list)\(\s*\"([A-Z_]+)\"", source))
    table = (ROOT / "docs" / "run-a-server.md").read_text("utf-8")
    rows = "\n".join(line for line in table.splitlines() if line.startswith("| `"))
    assert set(re.findall(r"`([A-Z_]{4,})`", rows)) == read


def test_the_addresses_exist() -> None:
    known = {re.sub(r"\{\w+\}", "x", str(getattr(r, "path", ""))) for r in router.routes}
    for path in DOCS:
        for address in re.findall(r"/v1/[\w./{}]+", path.read_text("utf-8")):
            plain = re.sub(r"ord_\.\.\.|\{\w+\}", "x", address).rstrip(".")
            assert plain in known or plain.removeprefix("/v1") in known, address


def test_the_tables_are_what_the_code_does() -> None:
    """All but the storm, which takes a minute and has a CI job of its own."""
    assert _script().main(check=True, quick=True) == 0
