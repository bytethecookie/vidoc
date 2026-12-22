"""End-to-end check of the Install/Sign in buttons against the real Clips server with NO
mocked endpoints. The container is started with VIDOC_FAKE_INSTALL=2 so the install
job finishes in ~2 s without npm and without contacting any vendor.

Run:  webtest run clips/tests/ui_install_test.py --out ~/webtest-out/vidoc-ui5
"""
import os
import time
from pathlib import Path

from playwright.sync_api import sync_playwright
from webtest_helper import launch

URL = os.environ.get("VIDOC_URL", "http://127.0.0.1:8010")
OUT = Path(os.environ.get("WEBTEST_OUT", "/tmp"))


def drawer(page):
    return (page.evaluate("document.getElementById('authStatus').textContent"),
            page.evaluate("document.getElementById('authStatus').className"),
            page.evaluate("document.getElementById('cliVersion').textContent"),
            page.evaluate("document.getElementById('installButton').disabled"))


with sync_playwright() as playwright:
    browser = launch(playwright)
    page = browser.new_page(viewport={"width": 1280, "height": 1000})
    errors = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(URL, wait_until="networkidle")

    page.click("#settingsButton")
    page.wait_for_selector(".drawer.open")
    page.select_option("#provider", "claude")
    page.wait_for_timeout(900)
    print("before install:", drawer(page))
    print("Sign in disabled:", page.evaluate("document.getElementById('signInButton').disabled"))

    page.click("#installButton")
    deadline = time.time() + 25
    while time.time() < deadline:
        if not page.evaluate("document.getElementById('installButton').disabled"):
            break
        print("  installing:", page.evaluate("document.getElementById('installButton').textContent"),
            "|", page.evaluate("document.getElementById('authStatus').textContent"))
        time.sleep(1)

    pill, kind, version, disabled = drawer(page)
    deadline = time.time() + 15
    while time.time() < deadline and "Not installed" in pill:
        time.sleep(0.5)
        pill, kind, version, disabled = drawer(page)
    print("after install:", (pill, kind, version, disabled))
    print("modal:", page.locator("#modalTitle").text_content(), "-", page.locator("#modalMessage").text_content())
    page.click("#modalClose")
    if "Not installed" in pill or "undefined" in pill:
        raise SystemExit("FAIL: pill still says " + repr(pill))

    # the stub CLI prints no URL, so the error must appear inline, not as 'undefined'
    page.click("#signInButton")
    page.wait_for_selector("#authError:not([hidden])")
    print("inline sign-in error:", page.evaluate("document.getElementById('authError').textContent"))
    print("authPanel hidden:", page.evaluate("document.getElementById('authPanel').hidden"))
    page.click("#modalClose")

    for width, height in ((1280, 1000), (375, 1400)):
        for scheme in ("light", "dark"):
            shot = browser.new_page(viewport={"width": width, "height": height}, color_scheme=scheme)
            shot.goto(URL, wait_until="networkidle")
            shot.click("#settingsButton")
            shot.wait_for_selector(".drawer.open")
            shot.select_option("#provider", "claude")
            shot.wait_for_timeout(600)
            shot.screenshot(path=str(OUT / f"real-settings-claude-{width}-{scheme}.png"), full_page=True)
            shot.close()

    print("console/page errors:", errors or "none")
    browser.close()
    print("PASS: real install job -> pill", repr(pill))
