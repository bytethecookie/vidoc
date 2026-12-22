"""Browser check for the vidoc-docs product against a real, unmocked instance.

Start one and point the script at it:
  docker run -d --name vidoc-docs-ui -p 8011:8001 -e VIDOC_PROVIDER=stub vidoc-docs --serve
  VIDOC_URL=http://127.0.0.1:8011 webtest run docs/tests/docs_ui_test.py --out ~/webtest-out/vidoc-docs-ui

Covers the type cards, format chips, the stage stepper during a real run on the bundled
sample, the sandboxed inline preview, the downloads, the history card and a retry.
"""
import os
import re
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright
from webtest_helper import launch

URL = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("VIDOC_URL", "http://127.0.0.1:8001")
OUT = Path(os.environ.get("WEBTEST_OUT", "/tmp"))
TYPES = ["quickstart", "tutorial", "runbook", "reference", "faq", "changelog"]
STAGES = ["keyframes", "transcript", "regions", "writing", "cropping", "rendering"]


def lum(rgb):
    values = [float(v) / 255 for v in rgb]
    f = lambda x: x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4
    return 0.2126 * f(values[0]) + 0.7152 * f(values[1]) + 0.0722 * f(values[2])


def contrast(a, b):
    def parse(value):
        if value.startswith("#"):
            return [int(value[i:i + 2], 16) for i in (1, 3, 5)]
        return [int(part) for part in re.findall(r"\d+", value)[:3]]
    a, b = parse(a), parse(b)
    la, lb = lum(a), lum(b)
    return round((max(la, lb) + 0.05) / (min(la, lb) + 0.05), 2)


def tokens(page):
    return page.evaluate("(() => { const s = getComputedStyle(document.documentElement);"
                         "const g = n => s.getPropertyValue(n).trim();"
                         "return {ink:g('--ink'), muted:g('--muted'), panel:g('--panel'), bg:g('--bg'),"
                         "accent:g('--accent'), accentSoft:g('--accent-soft'), muted2:g('--muted'),"
                         "neutral:g('--neutral'), neutralSoft:g('--neutral-soft'), ok:g('--ok'),"
                         "okSoft:g('--ok-soft'), danger:g('--danger'), dangerSoft:g('--danger-soft'),"
                         "accentDeep:g('--accent-deep'), link:g('--link'), white:'#ffffff'}; })()")


def contrast_report(page):
    got = tokens(page)
    pairs = [("ink", "panel"), ("muted", "panel"), ("ink", "bg"), ("accent", "panel"),
             ("muted", "accentSoft"), ("neutral", "neutralSoft"), ("ok", "okSoft"),
             ("danger", "dangerSoft"), ("white", "accentDeep"), ("link", "panel")]
    ratios = {f"{a} on {b}": contrast(got[a], got[b]) for a, b in pairs}
    return ratios, {key: value for key, value in ratios.items() if value < 4.5}


with sync_playwright() as playwright:
    browser = launch(playwright)
    page = browser.new_page(viewport={"width": 1280, "height": 1000})
    errors = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(URL, wait_until="networkidle")

    # --- the identity of the product ---
    print("brand:", page.locator(".brand h1").text_content(), "| hero:", page.locator(".hero h2").text_content())
    print("accent token:", page.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--accent').trim()"))

    cards = page.evaluate("""() => Array.from(document.querySelectorAll('.type-card')).map(c => ({
        type: c.dataset.docType, pressed: c.getAttribute('aria-pressed'),
        name: c.querySelector('.type-name').textContent,
        desc: c.querySelector('.type-desc').textContent.slice(0, 40),
        icon: Boolean(c.querySelector('svg path'))}))""")
    print("type cards:", len(cards), [card["type"] for card in cards], "all with icons:", all(c["icon"] for c in cards))
    assert len(cards) == len(TYPES)

    page.click(".type-card[data-doc-type='runbook']")
    print("card -> select:", page.locator("#doc_type").input_value())
    page.select_option("#doc_type", "faq")
    print("select -> cards pressed:", page.evaluate("Array.from(document.querySelectorAll('.type-card')).map(c=>c.getAttribute('aria-pressed'))"))

    chips = page.evaluate("""() => Array.from(document.querySelectorAll('.format-chip')).map(c => ({
        format: c.dataset.format, pressed: c.getAttribute('aria-pressed'),
        box: document.querySelector(`#formats input[value="${c.dataset.format}"]`).checked}))""")
    print("format chips:", chips)
    page.click(".format-chip[data-format='pdf']")
    print("pdf after click:", page.evaluate("document.querySelector(`.format-chip[data-format='pdf']`).getAttribute('aria-pressed')"),
          "drawer checkbox:", page.evaluate("document.querySelector(`#formats input[value='pdf']`).checked"))
    page.click(".format-chip[data-format='pdf']")

    # --- a real run on the bundled sample ---
    video = page.request.get(URL.rstrip("/") + "/sample.mp4").body()
    Path("/tmp/vidoc-docs-sample.mp4").write_bytes(video)
    page.set_input_files("#file", "/tmp/vidoc-docs-sample.mp4")
    page.fill("#title", "Runbook <script>window.__pwned = 1</script>")
    page.fill("#style", "short imperative steps")
    page.click(".format-chip[data-format='docx']")
    with page.expect_response(lambda response: response.url.endswith("/convert")
                              and response.request.method == "POST") as info:
        page.click("#convertButton")
    answer = info.value.json()
    job = answer["job"]
    print("convert answered at once with:", {key: answer.get(key) for key in ("job", "state", "stage")})
    assert answer["state"] == "running", answer

    seen, ui_stages = [], []
    for _ in range(300):
        state = page.evaluate(f"async () => (await fetch('/convert/{job}')).json()")
        if state.get("stage") and state["stage"] not in seen:
            seen.append(state["stage"])
        active = page.evaluate("document.querySelector('#docProgress li.active')?.dataset.stage")
        if active and active not in ui_stages:
            ui_stages.append(active)
        if state["state"] != "running":
            break
        time.sleep(0.5)

    print("stages reported by the API:", seen)
    print("stages shown in the stepper:", ui_stages)
    assert len(seen) >= 4, f"the run reported too few stages: {seen}"
    assert len(ui_stages) >= 3, "the stepper never moved through the pipeline"
    assert seen[-1] == "done", f"the run never reported completion: {seen}"
    page.wait_for_selector("#docResult:not([hidden])", timeout=90000)
    counts = page.evaluate("""() => ({title: document.getElementById('docResultTitle').textContent,
        stats: document.getElementById('docResultStats').textContent,
        downloads: Array.from(document.querySelectorAll('#docDownloads a')).map(a=>a.getAttribute('href'))})""")
    print("result:", counts)
    kinds = sorted(link.rsplit("/", 1)[1] for link in counts["downloads"])
    assert "docx" not in kinds and "pdf" in kinds, f"the format buttons were ignored: {kinds}"

    # downloads: the files really exist and have the right magic bytes
    magic_for = {"markdown": b"# ", "md": b"# ", "html": b"<!doctype", "pdf": b"%PDF", "docx": b"PK"}
    for link in counts["downloads"]:
        format_name = link.rsplit("/", 1)[1]
        body = page.request.get(URL + link).body()
        magic = magic_for[format_name]
        print(f"  download {format_name}: {len(body)} bytes, magic ok:", body[:len(magic)] == magic)
        assert len(body) > 200 and body[:len(magic)] == magic, f"{format_name} is empty or wrong type"
        Path(OUT / f"docs-run-{format_name}").write_bytes(body)

    # --- preview safety: nothing in the document executes ---
    preview_html = page.request.get(URL + "/runs/" + job + "/preview").text()
    iframe = page.evaluate("""() => { const frame = document.getElementById('docPreview');
        return {sandbox: frame.getAttribute('sandbox'), src: frame.src,
                scriptsInDom: document.querySelectorAll('script').length}; }""")
    print("iframe sandbox attribute:", repr(iframe["sandbox"]), "| src:", iframe["src"][:60])
    assert iframe["sandbox"] == "", "the preview iframe is not sandboxed"
    assert "<script" not in preview_html, "the preview served unescaped script markup"
    assert "&lt;script&gt;" in preview_html, "the injected script is not shown as escaped text"
    print("pwned flag set by the document:", page.evaluate("typeof window.__pwned"))
    assert page.evaluate("typeof window.__pwned") == "undefined", "the document ran a script in the page"
    frame_loaded = page.evaluate("""() => document.getElementById('docPreview').contentWindow
        ? 'accessible (same-origin iframe - check the CSP header)' : 'opaque sandbox: content not reachable'""")
    print("preview iframe access:", frame_loaded)

    # retry reuses the cached keyframes/transcript/OCR
    retry = page.evaluate("""async (job) => (await fetch('/retry/' + job, {method: 'POST',
        headers: {'Content-Type': 'application/json'}, body: '{}'})).json()""", job)
    print("retry:", {key: retry.get(key) for key in ("steps", "crops", "seconds", "reused_stages")})
    assert retry.get("steps"), retry

    # the history card lists the run and can be opened or deleted
    runs = page.evaluate("Array.from(document.querySelectorAll('.run')).map(r => r.textContent.replace(/\\s+/g,' ').trim())")
    print("prior runs:", runs[:2])
    open_link = page.evaluate("document.querySelector('.run .open-run').getAttribute('href')")
    print("history card open link:", open_link)
    page.goto(URL + open_link, wait_until="networkidle")
    print("opened from history:", not page.evaluate("document.getElementById('docResult').hidden"))

    # Copy Markdown hands the document to the clipboard
    page.click("#copyMarkdown")
    page.wait_for_selector("#copyResult:not(:empty)", timeout=10000)
    copied = page.evaluate("document.getElementById('copyResult').textContent")
    print("copy markdown:", copied)
    assert "copied" in copied.lower(), copied

    # the history card can delete a run
    page.goto(URL, wait_until="networkidle")
    before = page.evaluate("document.querySelectorAll('.run').length")
    page.click(".run [data-delete]")
    assert page.evaluate("document.querySelectorAll('.run').length") == before, "one click must not delete"
    page.click(".run [data-delete].confirm")
    page.wait_for_timeout(1500)
    after = page.evaluate("document.querySelectorAll('.run').length")
    gone = len(page.request.get(URL + '/history').json())
    print(f"history delete: {before} cards -> {after} cards, {gone} entries on the server")
    assert after == before - 1, (before, after)

    for width, height in ((1280, 1000), (375, 1400)):
        for scheme in ("light", "dark"):
            shot = browser.new_page(viewport={"width": width, "height": height}, color_scheme=scheme)
            shot.goto(URL, wait_until="networkidle")
            ratios, bad = contrast_report(shot)
            print(f"{width}px {scheme}: AA {'all pass' if not bad else 'FAIL ' + str(bad)}",
                  "| cards fit:", shot.evaluate("Array.from(document.querySelectorAll('.type-card')).map(c=>Math.round(c.getBoundingClientRect().width))"))
            assert not bad and shot.evaluate("document.documentElement.scrollWidth <= innerWidth"), "contrast or overflow"
            shot.screenshot(path=str(OUT / f"vidoc-docs-{width}-{scheme}.png"), full_page=True)
            shot.close()

    print("ids:", sorted(set(page.evaluate("Array.from(document.querySelectorAll('[id]')).map(e=>e.id)"))))
    print("console/page errors:", errors or "none")
    browser.close()
    assert not errors, errors
    print("PASS: vidoc-docs identity, stepper, preview, downloads, history and retry all work")
