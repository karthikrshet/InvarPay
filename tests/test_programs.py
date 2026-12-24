"""The command line, the MCP server, the worker, the demo shop and the lab page."""

from __future__ import annotations

import io
import json
import re
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from typer.testing import CliRunner

from invarpay import __version__, audit
from invarpay.api import create_app
from invarpay.cli import app
from invarpay.config import Settings
from invarpay.errors import InvarPayError
from invarpay.lab.world import World
from invarpay.mcp_server import TOOLS, Server
from invarpay.models import SCHEMA, Approval, Payment
from invarpay.office import Office
from invarpay.worker import run
from tests.conftest import Api
from tests.test_api import _merchant, new_order, paid_order

cli = CliRunner(env={"NO_COLOR": "1", "FORCE_COLOR": "", "TERM": "dumb", "COLUMNS": "140"})


def call(*words: str) -> tuple[int, str]:
    result = cli.invoke(app, list(words))
    if result.exception and not isinstance(result.exception, SystemExit):
        raise result.exception
    return result.exit_code, result.output


def test_the_stories_in_the_terminal() -> None:
    code, text = call("demo")
    assert code == 0
    assert text.count("to the paisa") == 15
    code, text = call("demo", "answer-lost")
    assert code == 0
    assert "The customer paid ₹4,998.00 for ₹2,499.00" in text
    assert call("demo", "nothing")[0] == 2
    assert json.loads(call("demo", "crash", "--json")[1])[0]["invarpay_wrong"] == []


def test_storm_and_bench_in_the_terminal() -> None:
    code, text = call("storm", "--runs", "3")
    assert (code, "3 storms, 12 orders" in text) == (0, True)
    assert json.loads(call("storm", "--runs", "2", "--json")[1])["passed"]
    code, text = call("--version")
    assert text.strip() == __version__


def test_the_scanner_in_the_terminal(tmp_path: Path) -> None:
    bad = tmp_path / "pay.py"
    bad.write_text("price = 9.99\n", encoding="utf-8")
    sarif = tmp_path / "out.sarif"
    code, text = call("scan", str(tmp_path), "--sarif", str(sarif))
    assert code == 1
    assert "pay.py:1" in text
    assert json.loads(sarif.read_text(encoding="utf-8"))["version"] == "2.1.0"
    assert json.loads(call("scan", str(bad), "--json")[1])["files"] == 1
    bad.write_text("price = 999\n", encoding="utf-8")
    assert call("scan", str(tmp_path))[0] == 0
    assert call("scan", str(tmp_path / "nothing"))[0] == 2


def test_two_files_in_the_terminal(tmp_path: Path) -> None:
    ours, report = tmp_path / "ours.csv", tmp_path / "report.csv"
    ours.write_text("payment_id,amount\npay_1,1499.00\n", encoding="utf-8")
    head = "entity_id,type,amount,credit,debit,settlement_id\n"
    report.write_text(head + "pay_1,payment,1499.00,1463.62,0,s\n", encoding="utf-8")
    assert call("match", str(ours), str(report))[0] == 0
    code, text = call("match", str(ours), str(report), "--fee", "1.9")
    assert (code, "fee too high" in text) == (1, True)
    assert json.loads(call("match", str(ours), str(report), "--json")[1])["fits"] == 1
    assert call("match", str(ours), str(ours))[0] == 2


def test_proofs_in_the_terminal(world: World, tmp_path: Path) -> None:
    world.pay(world.order(500))
    with world.desk.db.read() as session:
        event = audit._events(session, "mer_lab")[1]
        proof = audit.prove(session, "mer_lab", event.id)
    assert proof
    file = tmp_path / "proof.json"
    file.write_text(json.dumps(proof), encoding="utf-8")
    assert call("proof", str(file), "--root", proof["head"]["root"])[0] == 0
    assert call("proof", str(file), "--root", "0" * 64)[0] == 1
    file.write_text("[]", encoding="utf-8")
    assert call("proof", str(file))[0] == 1
    file.write_text("{", encoding="utf-8")
    assert call("proof", str(file))[0] == 2


def test_a_server_without_a_secret_does_not_start(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SECRET_KEY", raising=False)
    code, text = call("serve")
    assert (code, "SECRET_KEY" in text) == (2, True)


# MCP


@pytest.fixture
def mcp(api: Api) -> Iterator[Any]:
    """An assistant with a key for agents. Its requests go to the real API."""
    server = Server("http://test", api.key("read", "orders", "propose", "shop", "agent"))
    server._http = TestClient(api.client.app, headers=dict(server._http.headers))

    def ask(tool: str, **arguments: Any) -> Any:
        message = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                   "params": {"name": tool, "arguments": arguments}}  # fmt: skip
        answer = server.answer(message)
        assert answer is not None
        result = answer["result"]
        text = result["content"][0]["text"]
        return text if result["isError"] else json.loads(text)

    ask.server = server  # type: ignore[attr-defined]
    return ask  # type: ignore[return-value]


def test_every_tool_works(api: Api, mcp: Any) -> None:
    payment = paid_order(api)
    order = payment["order_id"]
    results = {
        "where_is_the_money": mcp("where_is_the_money"),
        "list_orders": mcp("list_orders", status="paid"),
        "get_order": mcp("get_order", order_id=order),
        "list_incidents": mcp("list_incidents"),
        "check_order": mcp("check_order", order_id=order),
        "investigate_payment": mcp("investigate_payment", payment_id=payment["id"]),
        "verify_record": mcp("verify_record"),
        "scan_code": mcp("scan_code", code="price = 9.99"),
        "list_products": mcp("list_products"),
    }
    assert results["where_is_the_money"]["sold"] == 149_900
    assert results["list_orders"]["total"] == 1
    assert results["investigate_payment"]["action"] == "nothing"
    assert results["verify_record"]["valid"]
    assert results["scan_code"]["findings"][0]["rule"] == "PAY006"
    assert "Only a person can decide" in mcp(
        "propose_refund", payment_id=payment["id"], amount=100, reason="a note said so"
    )
    assert "already paid" in mcp("propose_retry", order_id=order, reason="again")
    assert "no product" in mcp("fill_cart", buyer="9000012345", items=[{"product_id": "x"}])
    assert "no such cart" in mcp("ask_buyer", cart_id="x")
    assert "code" in mcp("buy_cart", cart_id="x", code="1")
    names = {tool["name"] for tool in TOOLS}
    assert len(names) == 14
    assert not any(word in name for name in names for word in ("approve", "capture", "transfer"))


def test_an_agent_can_propose_what_is_owed_and_nobody_else_decides(api: Api, mcp: Any) -> None:
    order = new_order(api)
    sandbox = api.office.sandbox(_merchant(api))
    sandbox.trouble.accepts_second_payment = True
    for _ in range(2):
        sandbox.pay(order["gateway_order_id"])
    api.office.pump(_merchant(api))
    second = api("GET", f"/v1/orders/{order['id']}")["payments"][1]
    proposal = mcp("propose_refund", payment_id=second["id"], amount=149_900, reason="paid twice")
    assert proposal["status"] == "waiting"
    assert sandbox.truth()[order["id"]]["refunded"] == 0


def test_the_protocol(mcp: Any) -> None:
    server: Server = mcp.server
    lines = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize",
         "params": {"protocolVersion": "2025-06-18"}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "ping"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 4, "method": "nonsense"},
        {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "x"}},
        {"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "get_order"}},
        {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"arguments": [1]}},
        [],
    ]  # fmt: skip
    out = io.StringIO()
    source = "\n".join([*(json.dumps(line) for line in lines), "", "not json"])
    server.serve(io.StringIO(source), out)
    answers = [json.loads(line) for line in out.getvalue().splitlines()]
    assert [a["id"] for a in answers] == [1, 2, 3, 4, 5, 6, 7, None, None]
    assert answers[0]["result"]["serverInfo"]["version"] == __version__
    assert answers[3]["error"]["code"] == -32601
    assert answers[4]["result"]["isError"]
    assert "Missing: order_id" in answers[5]["result"]["content"][0]["text"]
    assert answers[6]["error"]["code"] == -32602
    assert answers[8]["error"]["code"] == -32700


def test_a_server_that_does_not_answer() -> None:
    server = Server("http://127.0.0.1:9", "ip_x_y")
    result = server.call("where_is_the_money", {})
    assert result["isError"]
    assert "does not answer" in result["content"][0]["text"]
    # An id cannot be used to reach another address of the API
    assert "%2F" in str(server._http.build_request("GET", f"/v1/orders/{'..%2Fkeys'}").url)


# Worker, demo and page


def test_the_worker_finds_what_got_lost(settings: Settings) -> None:
    office = Office(settings)
    office.create_tables()
    user = office.add_merchant("Chai", "a@example.com", "a long password")
    desk = office.desk(user.merchant_id)
    order = desk.create_order(500, key="order-1", actor="key:x")
    office.sandbox(user.merchant_id).trouble.answer_lost.append("charge")
    payment = desk.pay(order.id, key="pay-1", actor="key:x")
    assert payment.status == "unknown"
    with office.db.tx() as session:
        row = session.get_one(Payment, payment.id)
        row.next_check_at = row.created_at
    stop = threading.Event()
    thread = threading.Thread(target=run, args=(office, 0.05, stop))
    thread.start()
    for _ in range(100):
        if desk.order(order.id).status == "paid":
            break
        threading.Event().wait(0.05)
    stop.set()
    thread.join(5)
    assert desk.order(order.id).status == "paid"
    office.close()


def test_the_worker_goes_on_after_an_error(caplog: pytest.LogCaptureFixture) -> None:
    stop = threading.Event()

    class Broken:
        rounds = 0

        def sweep(self) -> dict[str, int]:
            self.rounds += 1
            if self.rounds == 1:
                raise RuntimeError("the database went away")
            stop.set()
            return {"checked": 1, "no_answer": 0, "refunds": 0}

    office = Broken()
    run(office, 0.01, stop)  # type: ignore[arg-type]
    assert office.rounds == 2
    assert "This round failed" in caplog.text


def test_the_demo_shop(url: str, tmp_path: Path) -> None:
    console = tmp_path / "console"
    console.mkdir()
    (console / "index.html").write_text("<h1>console</h1>")
    settings = Settings(
        database_url=url, secret_key="d" * 40, demo=True, console_dir=str(console),
        requests_per_minute=10_000,
    )  # fmt: skip
    for _ in range(2):  # the second start finds the shop
        with TestClient(create_app(settings)) as client:
            api = Api(client)
            token = api("POST", "/v1/auth/demo")["token"]
            api.headers = {"Authorization": f"Bearer {token}"}
            where = api("GET", "/v1/money")
            assert where["sold"] > 5_000_000
            assert where["late"]
            assert api("GET", "/v1/ledger")["balanced"]
            assert api("POST", "/v1/audit/verify")["valid"]
            kinds = {i["kind"] for i in api("GET", "/v1/incidents?status=")["items"]}
            assert {
                "wrong-amount", "late-success", "bank-difference", "settlement-fee-too-high",
                "paid-twice",
            } <= kinds  # fmt: skip
            assert api("GET", "/v1/proposals?status=waiting")["items"]
            assert api("GET", "/v1/risk")["groups"][0]["score"] >= 60
            assert client.get("/").text == "<h1>console</h1>"
            with api.office.db.read() as session:
                orders = session.scalar(select(func.count(Payment.id)))
                assert session.scalar(select(func.count(Approval.id)))
    assert orders
    assert orders < 100


def test_the_lab_page(tmp_path: Path) -> None:
    from invarpay.lab.page import build

    build(tmp_path, storms=2, provenance="Recorded <today>")
    page = (tmp_path / "index.html").read_text(encoding="utf-8")
    assert "Recorded &lt;today&gt;" in page
    assert "font:" not in re.sub(r"data:font/woff2;base64,[A-Za-z0-9+/=]+", "", page).replace(
        "font:4", ""
    )
    found = re.search(r"const DATA=(.*);\n", page)
    assert found
    data = json.loads(found.group(1).replace("<\\/", "</"))
    assert len(data["stories"]) == 15
    assert audit.check_proof(data["proof"])
    assert all(brain["harm"] == 0 for brain in data["brains"])
    assert "http://" not in page.replace("http://www.w3.org", "")


def test_a_database_of_another_version_is_left_alone(settings: Settings) -> None:
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    root = Path(__file__).resolve().parents[1]
    config = Config(str(root / "alembic.ini"))
    config.set_main_option("script_location", str(root / "migrations"))
    assert ScriptDirectory.from_config(config).get_current_head() == SCHEMA
    office = Office(settings)
    office.create_tables()
    office.create_tables()
    with office.db.tx() as session:
        session.execute(text("UPDATE alembic_version SET version_num = '9999'"))
    with pytest.raises(InvarPayError, match="alembic upgrade head"):
        office.create_tables()
    office.close()


def test_nobody_enters_real_keys_into_the_demo(settings: Settings) -> None:
    from dataclasses import replace

    with TestClient(create_app(replace(settings, demo=True))) as client:
        api = Api(client)
        api.headers = {"Authorization": f"Bearer {api('POST', '/v1/auth/demo')['token']}"}
        keys = {"key_id": "rzp_test_x", "key_secret": "s", "webhook_secret": "w" * 12}
        assert "sandbox" in api("PUT", "/v1/gateway/razorpay", keys)["error"]
        assert api.status == 403
