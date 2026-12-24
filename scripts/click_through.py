"""Clicks through the console like a person would. Needs a server with the demo shop."""

from __future__ import annotations

import sys

from playwright.sync_api import Page, expect, sync_playwright

PAGES = ["money", "orders", "decisions", "settlements", "books", "record", "connected"]
PAGES += ["shop", "code", "settings"]


def main(base: str, browser_path: str | None = None) -> None:
    with sync_playwright() as play:
        browser = play.chromium.launch(executable_path=browser_path, args=["--no-sandbox"])
        page = browser.new_page(viewport={"width": 1360, "height": 950})
        problems: list[str] = []
        page.on("pageerror", lambda error: problems.append(str(error)))
        page.on(
            "console",
            lambda message: (
                problems.append(message.text)
                if message.type == "error" and "409 (Conflict)" not in message.text
                else None
            ),
        )
        walk(page, base)
        page.set_viewport_size({"width": 390, "height": 844})
        for name in PAGES:
            page.goto(f"{base}/{name}/")
            page.wait_for_selector("h1")
            page.wait_for_timeout(600)
            width = page.evaluate("document.documentElement.scrollWidth")
            assert width <= 390, f"{name} is {width} pixels wide on a phone"
        browser.close()
        assert not problems, problems
    print("Every page works")


def walk(page: Page, base: str) -> None:
    def go(name: str) -> None:
        page.get_by_role("navigation").get_by_role("link", name=name, exact=True).click()

    page.goto(f"{base}/")
    page.get_by_role("button", name="Open the demo shop").click()
    expect(page.get_by_role("heading", name="Where is the money?")).to_be_visible()
    expect(page.locator(".split")).to_have_count(2)

    go("Orders")
    page.get_by_role("button", name="Create the order").click()
    page.get_by_text("Break something first").click()
    page.get_by_role("button", name="The answer gets lost").click()
    expect(page.locator(".done")).to_contain_text("InvarPay writes down: unknown")
    page.get_by_role("button", name="Investigate").click()
    expect(page.locator(".sheet").first).to_contain_text("do not charge again")
    page.get_by_role("button", name="Charge the customer").click()
    expect(page.locator(".problem")).to_contain_text("already paid")
    page.get_by_label("Refund, in rupees").fill("500")
    page.get_by_role("button", name="Propose it").click()
    expect(page.locator(".done")).to_contain_text("Nothing has moved yet")

    go("Decisions")
    page.get_by_role("button", name="Yes, refund it").first.click()
    expect(page.locator(".done")).to_contain_text("is processed")

    go("Settlements")
    page.get_by_role("button", name="Let the sandbox pay out").click()
    expect(page.locator(".done")).to_contain_text("with a problem")

    go("Books")
    expect(page.locator(".done")).to_contain_text("The two sides are equal")

    go("Record")
    page.get_by_role("button", name="Compute every hash again").click()
    expect(page.locator(".done")).to_contain_text("are as they were written")

    go("Connected orders")
    expect(page.locator("svg circle").first).to_be_visible()

    go("Agent shop")
    page.get_by_role("button", name="Into the cart").nth(1).click()
    page.get_by_role("button", name="Buy it with a guessed code").click()
    expect(page.locator(".problem")).to_contain_text("Ask the buyer first")
    page.get_by_role("button", name="Ask the buyer").click()
    expect(page.locator(".done")).to_contain_text("The buyer got a code")
    message = page.locator(".phone p").first
    expect(message).to_contain_text("is your code to buy")
    page.get_by_label("The code that the buyer tells the agent").fill(message.inner_text()[:6])
    page.get_by_role("button", name="Buy", exact=True).click()
    expect(page.get_by_text("Go to the order, and pay it")).to_be_visible()

    go("Code scanner")
    page.get_by_role("button", name="Scan it").click()
    expect(page.locator(".sheet")).to_contain_text("Charges again after a timeout")

    go("Settings")
    page.get_by_label("Name").fill("Claude")
    page.get_by_role("button", name="Create the key").click()
    expect(page.locator(".done")).to_contain_text("ip_")


if __name__ == "__main__":
    main(sys.argv[1].rstrip("/"), sys.argv[2] if len(sys.argv) > 2 else None)
