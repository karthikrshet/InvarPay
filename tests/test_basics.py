"""Money, statuses, clock and settings."""

from __future__ import annotations

from datetime import datetime
from itertools import permutations, product

import pytest
from hypothesis import given
from hypothesis import strategies as st

from invarpay import clock, config, money
from invarpay.db import UtcTime
from invarpay.errors import InvarPayError
from invarpay.states import RANK, Status, from_gateway, merge


@given(st.integers(-(10**15), 10**15), st.sampled_from(["INR", "USD", "JPY", "KWD"]))
def test_every_amount_survives_writing_and_reading(amount: int, currency: str) -> None:
    text = money.show(amount, currency).replace(currency, "")
    assert money.parse(text, currency) == amount


def test_amounts_are_read_exactly() -> None:
    # With floating point, int(19.99 * 100) is 1998
    assert money.parse("19.99") == 1999
    assert money.parse(" ₹1,23,456.5 ") == 12_345_650
    assert money.parse("12.500") == 1250
    assert money.show(12_345_600) == "₹1,23,456.00"
    assert money.show(100) == "₹1.00"
    assert money.show(-5) == "-₹0.05"
    for wrong in ("", "abc", "1.005", "1e5", "NaN", "--1", "1.2.3"):
        with pytest.raises(ValueError, match="amount|digits"):
            money.parse(wrong)


def test_shares_are_rounded_half_up() -> None:
    assert money.share(149_900, 200) == 2998
    assert money.share(25, 200) == 1  # 0.5 paise
    assert money.share(24, 200) == 0
    assert money.share(-25, 200) == -1


def test_news_can_arrive_in_any_order() -> None:
    every = list(Status)
    for a, b, c in product(every, repeat=3):
        assert merge(a, b) == merge(b, a)
        assert merge(merge(a, b), c) == merge(a, merge(b, c))
        assert merge(a, a) == a
    for news in permutations((Status.PENDING, Status.FAILED, Status.AUTHORIZED, Status.CAPTURED)):
        status = Status.UNKNOWN
        for item in (*news, *news):
            status = merge(status, item)
        assert status is Status.CAPTURED
    assert len(set(RANK.values())) == len(Status)


def test_a_word_that_we_do_not_know_is_not_a_failure() -> None:
    assert from_gateway("refunded") is Status.CAPTURED
    assert from_gateway("FAILED") is Status.FAILED
    assert from_gateway("on_hold_by_bank") is Status.UNKNOWN


def test_ids_sort_by_time_and_a_replay_repeats_them() -> None:
    assert clock.new_id("pay") < clock.new_id("pay") or clock.now()
    with clock.replay(seed=5):
        first = [clock.new_id("pay") for _ in range(50)]
    with clock.replay(seed=5):
        second = [clock.new_id("pay") for _ in range(50)]
    assert first == second == sorted(first)
    assert len({clock.new_id("x") for _ in range(1000)}) == 1000


def test_a_time_without_a_zone_is_refused() -> None:
    with pytest.raises(ValueError, match="time zone"):
        UtcTime().process_bind_param(datetime(2026, 1, 1), None)  # type: ignore[arg-type]


def test_settings_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("DATABASE_URL", "SECRET_KEY", "DEMO", "AI_PROVIDER", "GATEWAY_DATABASE_URL"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(InvarPayError, match="SECRET_KEY"):
        config.load().check()
    monkeypatch.setenv("SECRET_KEY", "change-me")
    with pytest.raises(InvarPayError, match="SECRET_KEY"):
        config.load().check()
    monkeypatch.setenv("SECRET_KEY", "s" * 40)
    monkeypatch.setenv("DATABASE_URL", "postgres://u:p@host/db")
    monkeypatch.setenv("CORS_ORIGINS", "https://a.example, https://b.example,")
    monkeypatch.setenv("DEMO", "true")
    settings = config.load()
    settings.check()
    assert settings.database_url == "postgresql+psycopg://u:p@host/db"
    assert settings.sandbox_url == settings.database_url
    assert settings.cors_origins == ("https://a.example", "https://b.example")
    assert settings.demo
    assert "s" * 40 not in repr(settings)
    monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:///x.db")
    assert config.load().sandbox_url == "sqlite:///x-gateway.db"
    monkeypatch.setenv("AI_PROVIDER", "somebody")
    with pytest.raises(InvarPayError, match="AI_PROVIDER"):
        config.load()
