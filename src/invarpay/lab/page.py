"""Builds the demo page. Every number on it is measured while it is being built."""

from __future__ import annotations

import base64
import html
import json
from pathlib import Path
from typing import Any

from invarpay import __version__, audit
from invarpay.clock import replay
from invarpay.lab.bench import BAD_BRAINS, examine, selftest
from invarpay.lab.stories import PRICE, tell_all
from invarpay.lab.storm import storm
from invarpay.lab.world import World

HERE = Path(__file__).parent
URL = "https://karthikrshet.github.io/InvarPay/"


def _proof() -> dict[str, Any]:
    """The record of one payment, with a proof that the page can check by itself."""
    with replay(seed=7) as clock:
        world = World(clock)
        world.pay(world.order(PRICE))
        world.deliver()
        with world.desk.db.read() as session:
            event = next(
                e
                for e in audit._events(session, world.desk.merchant_id)
                if e.action == "payment.captured"
            )
            proof = audit.prove(session, world.desk.merchant_id, event.id)
        world.close()
    assert proof is not None
    return proof


def measure(storms: int) -> dict[str, Any]:
    brains = [examine(brain) for brain in (None, *BAD_BRAINS)]
    for brain in brains:
        del brain["rows"]
    return {
        "version": __version__,
        "stories": tell_all(),
        "storm": storm(storms),
        "brains": brains,
        "gate": selftest(),
        "proof": _proof(),
    }


def build(folder: Path, storms: int = 200, provenance: str = "") -> None:
    data = measure(storms)
    fonts = {
        path.stem: base64.b64encode(path.read_bytes()).decode()
        for path in (HERE / "fonts").glob("*.woff2")
    }
    page = (HERE / "page.html").read_text(encoding="utf-8")
    for name, content in fonts.items():
        page = page.replace(f"font:{name}", f"data:font/woff2;base64,{content}")
    # "</" inside a script element would end it
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    page = page.replace("/*DATA*/null", text)
    page = page.replace("PROVENANCE", html.escape(provenance or "Recorded on this computer."))
    page = page.replace("PAGE_URL", URL)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "index.html").write_text(page, encoding="utf-8")
    (folder / ".nojekyll").touch()
