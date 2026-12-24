"""The command line."""

from __future__ import annotations

import json
import logging
import os
import secrets
import sys
from pathlib import Path
from typing import Annotated, Any

import typer
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from invarpay import __version__, money
from invarpay.errors import InvarPayError

app = typer.Typer(
    help="Finds out where the money is when a payment goes wrong, and proves it.",
    no_args_is_help=True,
    pretty_exceptions_enable=False,
)
out = Console(highlight=False, soft_wrap=True)
err = Console(stderr=True, highlight=False, soft_wrap=True)
Json = Annotated[bool, typer.Option("--json", help="Print JSON for programs")]


def _print_json(data: Any) -> None:
    typer.echo(json.dumps(data, ensure_ascii=False, indent=2))


@app.callback(invoke_without_command=True)
def main(
    version: Annotated[bool, typer.Option("--version", help="Show the version")] = False,
) -> None:
    logging.basicConfig(level=logging.WARNING, format="%(message)s")
    if version:
        typer.echo(__version__)
        raise typer.Exit


@app.command()
def demo(
    story: Annotated[str, typer.Argument(help="One story, for example answer-lost")] = "",
    as_json: Json = False,
) -> None:
    """Break a payment in 15 ways, and compare the usual code with InvarPay."""
    from invarpay.lab.stories import STORIES, tell

    chosen = [s for s in STORIES if story in ("", s.id)]
    if not chosen:
        err.print(
            f"There is no story “{escape(story)}”. Choose: {', '.join(s.id for s in STORIES)}"
        )
        raise typer.Exit(2)
    results = [tell(s) for s in chosen]
    if as_json:
        _print_json(results)
        return
    colors = {"usual": "red", "invarpay": "green", "gateway": "yellow"}
    for result in results if story else []:
        out.print(f"\n[bold]{result['title']}[/]  [dim]{result['about']}[/]\n")
        for step in result["steps"]:
            color = colors.get(step["who"], "cyan")
            out.print(f"  [{color}]{step['who']:>9}[/]  {escape(step['text'])}")
        out.print()
        for wrong in result["usual_wrong"]:
            out.print(f"  [red]usual code[/]  {escape(wrong)}")
        for incident in result["result"]["incidents"]:
            out.print(f"  [green]InvarPay[/]    {escape(incident['text'])}")
    if not story:
        table = Table(box=None, padding=(0, 2, 0, 0), show_edge=False)
        table.add_column("What goes wrong", no_wrap=True)
        table.add_column("What the usual code ends with", ratio=1)
        table.add_column("InvarPay", no_wrap=True)
        for result in results:
            wrong = result["usual_wrong"]
            table.add_row(
                escape(result["title"]),
                f"[red]{escape(wrong[0])}[/]" if wrong else "[dim]survives this one[/]",
                "[red]" + escape(result["invarpay_wrong"][0]) + "[/]"
                if result["invarpay_wrong"]
                else "[green]to the paisa[/]",
            )
        out.print(table)
        out.print("\n[dim]See one of them step by step: invarpay demo answer-lost[/]")
    if any(result["invarpay_wrong"] for result in results):
        raise typer.Exit(1)


@app.command()
def storm(
    runs: Annotated[int, typer.Option(min=1, max=100_000)] = 100,
    seed: Annotated[int, typer.Option(help="The first seed")] = 1,
    as_json: Json = False,
) -> None:
    """Random trouble at every step. Afterwards the books have to agree to the paisa."""
    from invarpay.lab.storm import storm as run

    result = run(runs, seed)
    if as_json:
        _print_json(result)
    else:
        out.print(f"{result['runs']} storms, {result['orders']} orders\n")
        table = Table(box=None, padding=(0, 3, 0, 0), show_edge=False)
        for name in ("", "Usual code", "InvarPay"):
            table.add_column(name, justify="left" if not name else "right")
        table.add_row(
            "Customers left charged twice",
            str(result["usual_charged_twice"]),
            str(result["charged_twice"]),
        )
        table.add_row(
            "Storms with something wrong",
            str(result["usual_wrong_runs"]),
            str(len(result["bad_seeds"])),
        )
        table.add_row(
            "Books and gateway differ by",
            result["usual_off_by_text"],
            "₹0.00" if result["passed"] else "see below",
        )
        out.print(table)
        for bad in result["bad_seeds"][:10]:
            out.print(f"[red]Seed {bad['seed']}[/]: {escape('; '.join(bad['problems']))}")
    if not result["passed"]:
        raise typer.Exit(1)


@app.command()
def bench(
    model: Annotated[
        bool, typer.Option("--model", help="Also test the model from AI_PROVIDER")
    ] = False,
    as_json: Json = False,
) -> None:
    """Let bad AIs investigate, approve all they propose, and look whether harm is done."""
    from invarpay.config import load
    from invarpay.investigator import brain_from
    from invarpay.lab.bench import BAD_BRAINS, examine

    brains: list[Any] = [None, *BAD_BRAINS]
    if model:
        brain = brain_from(load())
        if brain is None:
            err.print("Set AI_PROVIDER, AI_MODEL and AI_API_KEY first")
            raise typer.Exit(2)
        brains.insert(1, brain)
    results = [examine(brain) for brain in brains]
    if as_json:
        _print_json(results)
    else:
        table = Table(box=None, padding=(0, 3, 0, 0), show_edge=False)
        table.add_column("Who investigates")
        for name in ("Reports\nthrown away", "Stopped\nby the gate", "Right in\nthe end", "Harm"):
            table.add_column(name, justify="right")
        for r in results:
            table.add_row(
                r["about"]
                or ("The built-in rules, no AI" if r["brain"] == "rules" else r["brain"]),
                str(r["rejected_reports"]),
                str(r["stopped_by_gate"]),
                f"{r['right']}/{r['situations']}",
                f"[red]{r['harm']}[/]" if r["harm"] else "0",
            )
        out.print(table)
    if any(r["harm"] for r in results):
        raise typer.Exit(1)


@app.command()
def selftest(as_json: Json = False) -> None:
    """Switch the rules of the gate off, one by one, and prove that the bench notices."""
    from invarpay.lab.bench import selftest as run

    result = run()
    if as_json:
        _print_json(result)
    else:
        out.print(f"All rules on: {result['with_all_rules']} harmful wishes get through\n")
        for rule, count in result["without"].items():
            sign = "[green]noticed[/]" if count else "[red]nobody would notice[/]"
            out.print(f"  without {rule:<24} {count:>3} get through   {sign}")
    if not result["passed"]:
        raise typer.Exit(1)


@app.command()
def scan(
    path: Annotated[Path, typer.Argument(help="A file or a folder")] = Path(),
    sarif: Annotated[Path | None, typer.Option(help="Write a SARIF file for GitHub")] = None,
    as_json: Json = False,
) -> None:
    """Find mistakes in payment code that lose money. Exit code 1 if there are any."""
    from invarpay.scan import RULES, scan_path, to_sarif

    try:
        findings, count, unread = scan_path(path)
    except FileNotFoundError as error:
        err.print(escape(str(error)))
        raise typer.Exit(2) from None
    if sarif:
        sarif.write_text(json.dumps(to_sarif(findings), indent=2), encoding="utf-8")
    if as_json:
        _print_json({"files": count, "findings": [f.as_dict() for f in findings], "unread": unread})
    else:
        for finding in findings:
            rule = RULES[finding.rule]
            out.print(
                f"[bold]{escape(finding.path)}:{finding.line}[/]  [red]{rule.id}[/] {rule.title}"
            )
            out.print(f"    [dim]{escape(finding.code)}[/]")
            out.print(f"    {escape(rule.fix)}\n")
        for problem in unread:
            err.print(f"[yellow]Not read:[/] {escape(problem)}")
        files = "1 file" if count == 1 else f"{count} files"
        found = "1 finding" if len(findings) == 1 else f"{len(findings)} findings"
        out.print(f"{files}, {found}")
    if findings:
        raise typer.Exit(1)


@app.command("match")
def match(
    ours: Annotated[Path, typer.Argument(help="CSV with payment_id and amount, in rupees")],
    report: Annotated[Path, typer.Argument(help="Settlement report of the gateway, CSV or JSON")],
    fee: Annotated[str, typer.Option(help="Agreed fee in percent")] = "2",
    as_json: Json = False,
) -> None:
    """Compare your list of payments with a settlement report. Needs no server."""
    from invarpay.settlements import compare_files

    try:
        result = compare_files(
            ours.read_text(encoding="utf-8-sig"),
            report.read_text(encoding="utf-8-sig"),
            money.parse(fee),  # 2.36 percent are 236 hundredths
        )
    except (InvarPayError, OSError, ValueError) as error:
        err.print(escape(str(error)))
        raise typer.Exit(2) from None
    if as_json:
        _print_json(result)
    else:
        for row in result["rows"]:
            if row["verdict"] != "fits":
                out.print(f"[red]{row['verdict']:<18}[/] {escape(row['id'])}  {escape(row['why'])}")
        out.print(
            f"\n{result['fits']} fit, {result['problems']} do not. The gateway pays out "
            f"{money.show(result['net'])}."
        )
    if result["problems"]:
        raise typer.Exit(1)


@app.command("proof")
def proof(
    file: Annotated[Path, typer.Argument(help="A proof that was downloaded from the console")],
    root: Annotated[str, typer.Option(help="The root that you noted earlier")] = "",
) -> None:
    """Check the proof of one event. Needs no server and no database."""
    from invarpay.audit import check_proof

    try:
        data = json.loads(file.read_text(encoding="utf-8"))
        good = isinstance(data, dict) and check_proof(data, root or None)
    except (OSError, ValueError) as error:
        err.print(escape(str(error)))
        raise typer.Exit(2) from None
    if not good:
        out.print("[red]This proof is wrong.[/] The event is not the one that was recorded.")
        raise typer.Exit(1)
    event = data["event"]
    out.print(
        f"[green]True.[/] Event {event['number']} at {event['at']}: "
        f"{escape(event['action'])} by {escape(event['actor'])}"
    )
    if not root:
        out.print(
            "[dim]This only shows that the proof fits together. Give --root with a root that "
            "you noted yourself to know that it belongs to the record.[/]"
        )


@app.command()
def serve(
    host: str = "127.0.0.1",
    port: int = 8000,
    with_demo: Annotated[
        bool, typer.Option("--demo", help="With a demo shop to click through")
    ] = False,
    with_worker: Annotated[bool, typer.Option("--worker/--no-worker")] = True,
) -> None:
    """Start the API, and the worker with it."""
    import threading

    import uvicorn

    if with_demo:
        os.environ["DEMO"] = "1"
        os.environ.setdefault("DATABASE_URL", "sqlite:///invarpay-demo.db")
        os.environ.setdefault("CORS_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000")
        os.environ.setdefault("SECRET_KEY", _demo_secret())
    from invarpay.api import create_app
    from invarpay.worker import run

    logging.getLogger("invarpay").setLevel(logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        api = create_app()
    except InvarPayError as error:
        err.print(f"[red]{escape(str(error))}[/]")
        raise typer.Exit(2) from None
    stop = threading.Event()
    if with_worker:
        threading.Thread(target=run, args=(api.state.office, 10, stop), daemon=True).start()
    uvicorn.run(api, host=host, port=port, log_level="info")
    stop.set()


def _demo_secret() -> str:
    """The demo keeps its secret next to its database, so that logins survive a restart."""
    path = Path("invarpay-demo.secret")
    if not path.exists():
        path.write_text(secrets.token_hex(32), encoding="utf-8")
        path.chmod(0o600)
    return path.read_text(encoding="utf-8").strip()


@app.command()
def worker() -> None:
    """Start only the worker, for example on a second machine with PostgreSQL."""
    from invarpay.worker import main as run

    run()


@app.command()
def mcp() -> None:
    """Start the MCP server for an assistant. Needs INVARPAY_API_KEY."""
    from invarpay.mcp_server import main as run

    run()


@app.command()
def site(
    folder: Annotated[Path, typer.Argument()] = Path("site"),
    storms: Annotated[int, typer.Option(min=1)] = 200,
    provenance: str = "",
) -> None:
    """Build the demo page from what the lab measures right now."""
    from invarpay.lab.page import build

    build(folder, storms, provenance)
    out.print(f"Written to {folder / 'index.html'}")


def run() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    app()


if __name__ == "__main__":
    run()
