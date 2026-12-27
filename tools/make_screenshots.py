#!/usr/bin/env python3
"""Capture the screens used in docs/ by running the real Quorum web app locally
with Playwright (headless Chromium).  Usage:  python3 tools/make_screenshots.py
"""
from __future__ import annotations

import os
import sys
import threading
import time
from http.server import ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from quorum.server import App, make_handler  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

PORT = 8791
DB = os.path.join(ROOT, "data", "quorum.db")
TENDERS = os.path.join(ROOT, "benchmark", "tenders")
SHOTS = os.path.join(ROOT, "docs", "screenshots")
T1_ID = "t1-led-street-lighting"
T1_RUN = "run_f1b10fb04a"


def main() -> None:
    os.makedirs(SHOTS, exist_ok=True)
    app = App(DB, TENDERS)
    httpd = ThreadingHTTPServer(("127.0.0.1", PORT), make_handler(app))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{PORT}"
    time.sleep(0.5)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        ctx = browser.new_context(viewport={"width": 1600, "height": 1000}, device_scale_factor=1.5)
        page = ctx.new_page()
        page.goto(base + "/")
        page.wait_for_selector("#tender-list .item")
        page.click(f'#tender-list .item[data-id="{T1_ID}"]')
        page.wait_for_timeout(600)
        page.screenshot(path=os.path.join(SHOTS, "01-tender-awaiting.png"))

        # open the finished run from the Runs list
        page.wait_for_selector(f'#run-list .item[data-id="{T1_RUN}"]')
        page.click(f'#run-list .item[data-id="{T1_RUN}"]')
        page.wait_for_selector(".hero", timeout=15000)
        page.wait_for_timeout(400)
        page.screenshot(path=os.path.join(SHOTS, "02-overview-recommendation.png"))

        page.click('#tabs button[data-tab="board"]')
        page.wait_for_selector(".feed .ev")
        page.wait_for_timeout(300)
        page.screenshot(path=os.path.join(SHOTS, "03-board-room-trace.png"))

        page.click('#tabs button[data-tab="bidders"]')
        page.wait_for_selector(".card")
        page.wait_for_timeout(300)
        page.screenshot(path=os.path.join(SHOTS, "04-bidder-B1.png"))
        b3 = page.locator(".card", has_text="Meridian Lighting Co.").first
        b3.scroll_into_view_if_needed()
        page.wait_for_timeout(200)
        b3.screenshot(path=os.path.join(SHOTS, "05-bidder-B3-manipulation.png"))

        page.click('#tabs button[data-tab="evidence"]')
        page.wait_for_selector(".doc")
        page.wait_for_timeout(300)
        page.screenshot(path=os.path.join(SHOTS, "06-guard-incidents.png"))
        page.locator(".doc").scroll_into_view_if_needed()
        page.wait_for_timeout(200)
        page.screenshot(path=os.path.join(SHOTS, "07-sanitized-document.png"))

        page.click('#tabs button[data-tab="report"]')
        page.wait_for_function("() => document.querySelector('#tab-body pre') && document.querySelector('#tab-body pre').textContent.length > 500", timeout=10000)
        page.wait_for_timeout(300)
        page.screenshot(path=os.path.join(SHOTS, "08-report.png"))

        # human approval gate: a named approver seals the recommendation
        page.click('#tabs button[data-tab="overview"]')
        page.wait_for_selector("#approver")
        page.fill("#approver", "H. Park — Procurement Director")
        page.fill("#appnote", "Reviewed the scorecard and the integrity findings. Approved for contract negotiation.")
        page.click("#btn-approve")
        page.wait_for_selector(".badge.ok:has-text('sealed by')", timeout=10000)
        page.wait_for_timeout(300)
        page.screenshot(path=os.path.join(SHOTS, "09-approved-sealed.png"))
        ctx.close()

        # phone viewport
        m = browser.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=2)
        mp = m.new_page()
        mp.goto(base + "/")
        mp.wait_for_selector("#tender-list .item")
        mp.click(f'#tender-list .item[data-id="{T1_ID}"]')
        mp.wait_for_selector(f'#run-list .item[data-id="{T1_RUN}"]')
        mp.click(f'#run-list .item[data-id="{T1_RUN}"]')
        mp.wait_for_selector(".hero", timeout=15000)
        mp.wait_for_timeout(400)
        mp.locator("#tender-head").scroll_into_view_if_needed()
        mp.wait_for_timeout(200)
        mp.screenshot(path=os.path.join(SHOTS, "10-mobile.png"), full_page=False)
        m.close()
        browser.close()
    httpd.shutdown()
    print("screenshots written to", SHOTS)


if __name__ == "__main__":
    main()
