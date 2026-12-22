"""Browser check for the Clips product against a real (unmocked) vidoc instance.

Start one, then point the script at it:
  docker run -d --name vidoc-clips -p 8010:8000 -e VIDOC_PROVIDER=stub -e VIDOC_WHISPER_MODEL=tiny vidoc --serve
  VIDOC_URL=http://127.0.0.1:8010 webtest run clips/tests/clips_ui_test.py --out ~/webtest-out/vidoc-clips

The test video is the sample bundled in the image, served by the app itself at
/sample.mp4. Set VIDOC_VIDEO to a URL or a local file path to try a longer clip.
"""
import os
import re
import sys
import time
import zipfile
from pathlib import Path

from playwright.sync_api import sync_playwright
from webtest_helper import launch

URL = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("VIDOC_URL", "http://127.0.0.1:8010")
VIDEO_SOURCE = os.environ.get("VIDOC_VIDEO", URL.rstrip("/") + "/sample.mp4")
LOCAL_VIDEO = "/tmp/vidoc-browser-sample.mp4"
OUT = Path(os.environ.get("WEBTEST_OUT", "/tmp"))


def lum(rgb):
    values = [float(v) / 255 for v in rgb]
    f = lambda x: x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4
    return 0.2126 * f(values[0]) + 0.7152 * f(values[1]) + 0.0722 * f(values[2])


def contrast(a, b):
    def parse(value):
        if value.startswith("#"):
            return [int(value[i:i + 2], 16) for i in (1, 3, 5)]
        parts = re.findall(r"\d+", value)
        return [int(p) for p in parts[:3]]
    a, b = parse(a), parse(b)
    la, lb = lum(a), lum(b)
    return round((max(la, lb) + 0.05) / (min(la, lb) + 0.05), 2)


def token_report(page):
    tokens = page.evaluate("(() => { const s = getComputedStyle(document.documentElement);"
                           "const g = n => s.getPropertyValue(n).trim(); return {ink:g('--ink'), muted:g('--muted'),"
                           "panel:g('--panel'), bg:g('--bg'), warm:g('--warm-ink'), warmSoft:g('--warm-soft'),"
                           "neutral:g('--neutral'), neutralSoft:g('--neutral-soft'), ok:g('--ok'), okSoft:g('--ok-soft'),"
                           "danger:g('--danger'), dangerSoft:g('--danger-soft'), accent:g('--accent'), accentSoft:g('--accent-soft')}; })()")
    pairs = [("ink", "panel"), ("muted", "panel"), ("ink", "bg"), ("warm", "warmSoft"),
             ("neutral", "neutralSoft"), ("ok", "okSoft"), ("danger", "dangerSoft")]
    ratios = {f"{a} on {b}": contrast(tokens[a], tokens[b]) for a, b in pairs}
    bad = {key: value for key, value in ratios.items() if value < 4.5}
    return ratios, bad


with sync_playwright() as playwright:
    browser = launch(playwright)
    page = browser.new_page(viewport={"width": 1280, "height": 1000})
    errors = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(URL, wait_until="networkidle")

    print("clips panel visible:", not page.evaluate("document.getElementById('panelClips').hidden"),
          "| no documentation panel on this product:",
          page.evaluate("document.getElementById('panelDocs') === null"))

    if VIDEO_SOURCE.startswith("http"):
        data = page.request.get(VIDEO_SOURCE).body()
    else:
        data = Path(VIDEO_SOURCE).read_bytes()
    Path(LOCAL_VIDEO).write_bytes(data)
    # a real drop, not just the file picker: the page once read the wrong property here
    import base64
    dropped = page.evaluate_handle("""(encoded) => { const bytes = Uint8Array.from(atob(encoded), c => c.charCodeAt(0));
        const transfer = new DataTransfer();
        transfer.items.add(new File([bytes], 'dropped.mp4', {type: 'video/mp4'})); return transfer; }""",
                                   base64.b64encode(data).decode())
    page.dispatch_event("#drop", "drop", {"dataTransfer": dropped})
    chosen = page.evaluate("[file.files.length, file.files[0]?.name, file.files[0]?.size, fileName.textContent]")
    print("dropped file:", chosen)
    assert chosen == [1, "dropped.mp4", len(data), "dropped.mp4"], chosen
    page.set_input_files("#file", LOCAL_VIDEO)
    print("uploaded video bytes:", len(data), "| drop label:", page.evaluate("document.getElementById('fileName').textContent"))

    STAGE = """() => ({src: stageImage.getAttribute('src') || '', width: stageImage.naturalWidth,
        loading: stageFrame.classList.contains('loading')})"""

    def preview_of(expected=""):
        """Wait for the preview to be redrawn with `expected` in its request, and return it."""
        page.wait_for_function("""(part) => stageImage.src.includes(part) && !stageFrame.classList.contains('loading')
            && stageImage.naturalWidth > 0""", arg=expected, timeout=30000)
        return page.evaluate(STAGE)

    # controls
    page.click("#countPlus")
    page.select_option("#clipLength", "30-60")
    page.fill("#brief", "practical advice")
    print("params:", page.evaluate("clipParams()"))

    page.click("#findClips")
    page.wait_for_selector("#progress li.active", timeout=20000)
    seen = []
    job = page.evaluate("clipJob")
    for _ in range(180):
        if page.evaluate("document.getElementById('progress').hidden"):
            break
        stage = page.evaluate("document.querySelector('#progress li.active')?.dataset.stage")
        if stage and stage not in seen:
            seen.append(stage)
        time.sleep(1)
    print("stages seen:", seen, "| job", job)

    page.wait_for_selector(".clip", timeout=30000)
    cards = page.evaluate("""() => Array.from(document.querySelectorAll('.clip')).map(c => ({
        id: c.dataset.id, score: c.querySelector('.score').textContent,
        title: c.querySelector('h3').textContent.slice(0, 40),
        hook: c.querySelector('.hook').textContent.slice(0, 30),
        range: c.querySelector('.range').textContent.trim().replace(/\\s+/g, ' '),
        thumb: c.querySelector('img').naturalWidth,
        kept: c.querySelector('.keep').checked}))""")
    print(f"cards: {len(cards)}")
    for card in cards:
        print("  ", card)

    notice = page.evaluate("document.getElementById('notice').textContent")
    print("notice:", notice[:120])

    # Play: seek to the clip start and stop at the end
    page.click(".clip:first-child .play")
    page.wait_for_selector("#player:not([hidden])")
    page.wait_for_timeout(2500)
    played = page.evaluate("""() => { const v = document.getElementById('sourceVideo');
        return {currentTime: v.currentTime, paused: v.paused, duration: v.duration,
                range: document.getElementById('playerRange').textContent}; }""")
    print("play state:", played)
    page.click("#stopPlayer")
    print("player hidden after stop:", page.evaluate("document.getElementById('player').hidden"))

    # keep / remove
    page.uncheck(".clip:first-child .keep")
    print("kept line:", page.evaluate("document.getElementById('kept').textContent"))
    page.check(".clip:first-child .keep")
    print("kept line after re-check:", page.evaluate("document.getElementById('kept').textContent"))

    # why details
    page.evaluate("document.querySelector('.clip .why summary').click()")
    print("reason text:", page.evaluate("document.querySelector('.clip .why p').textContent")[:90])

    # search again with new params (refind), reusing the saved transcript
    page.click("#searchToggle")
    page.select_option("#clipLength", "custom")
    page.fill("#clipMin", "6")
    page.fill("#clipMax", "12")
    page.click("#refind")
    page.wait_for_selector("#progress li.active", timeout=20000)
    page.wait_for_selector(".clip", timeout=30000)
    print("after refind:", page.evaluate("document.querySelectorAll('.clip').length"), "cards",
          "| durations:", page.evaluate("Array.from(document.querySelectorAll('.clip .dur')).map(e=>e.textContent)"))

    # trim: nudge the first clip's start half a second later, then type an exact end
    page.click(".clip:first-child .nudge[data-nudge='start'][data-delta='0.5']")
    page.fill(".clip:first-child .trim-end", "0:08")
    trimmed = page.evaluate("""() => { const c=document.querySelector('.clip');
        return {start: c.dataset.start, end: c.dataset.end, startInput: c.querySelector('.trim-start').value,
                range: c.querySelector('.range-time').textContent, dur: c.querySelector('.dur').textContent,
                bar: document.getElementById('exportSummary').textContent}; }""")
    print("trim:", trimmed)

    # bad trim is refused with a friendly message
    page.fill(".clip:first-child .trim-end", "0:00")
    print("bad trim message:", page.evaluate("document.querySelector('.clip .trim-error').textContent"))
    page.fill(".clip:first-child .trim-end", "0:08")

    # play the trimmed range
    page.click(".clip:first-child .play")
    page.wait_for_timeout(2000)
    assert page.evaluate("document.querySelector('.clip.selected') === document.querySelector('.clip:first-child')")
    print("play trimmed:", page.evaluate("""() => { const v=document.getElementById('sourceVideo');
        return {currentTime: v.currentTime, range: document.getElementById('playerRange').textContent}; }"""))
    page.click("#stopPlayer")

    # selecting another clip moves the editing controls and the preview to it
    second = page.evaluate("document.querySelector('.clip:nth-child(2)').dataset.id")
    page.click(".clip:nth-child(2) .clip-select")
    preview_of(f"clip={second}&")
    assert page.is_visible(".clip:nth-child(2) .trim") and not page.is_visible(".clip:first-child .trim")
    page.click(".clip:first-child .clip-select")

    # drop one clip from the selection, then put it back
    page.uncheck(".clip:nth-child(2) .keep")
    print("bar after uncheck:", page.evaluate("document.getElementById('exportSummary').textContent"))
    page.check(".clip:nth-child(2) .keep")

    # captions: style chips, each with a burned-in preview of the first selected clip
    print("preview:", preview_of("captions=none"))
    for style in ("clean", "pop", "box", "minimal"):
        page.click(f".caption-chip[data-style='{style}']")
        page.wait_for_timeout(150)
    print("selected style:", page.evaluate("captionStyle"),
          "| pressed chip:", page.evaluate("document.querySelector('.caption-chip[aria-pressed=\\'true\\']').dataset.style"),
          "| hint:", page.evaluate("document.getElementById('captionHint').textContent")[:70])
    page.click(".caption-chip[data-style='pop']")
    preview_of("captions=pop")
    page.check("#srtToggle")

    # caption position: Auto/Top/Middle/Bottom segmented control plus the fine-tune slider
    positions = page.evaluate("""() => Array.from(document.querySelectorAll('.position-chip')).map(c => ({
        position: c.dataset.position, pressed: c.getAttribute('aria-pressed'),
        width: Math.round(c.getBoundingClientRect().width)}))""")
    print("caption position chips:", positions)
    print("offset control hidden at auto:", page.evaluate("document.getElementById('offsetControl').hidden"))
    for position in ("top", "middle", "bottom", "auto"):
        page.click(f".position-chip[data-position='{position}']")
        src = preview_of(f"caption_position={position}")["src"]
        pressed = page.evaluate("document.querySelector('.position-chip[aria-pressed=\"true\"]')?.dataset.position")
        hint = page.evaluate("document.getElementById('captionHint').textContent")[:58]
        print(f"  {position}: pressed={pressed}, hint={hint}, preview query: {src.split('?')[1][:90]}")
        page.screenshot(path=str(OUT / f"caption-position-{position}.png"))
    page.click(".position-chip[data-position='top']")
    page.wait_for_timeout(1000)
    print("offset control visible at top:", not page.evaluate("document.getElementById('offsetControl').hidden"))
    for offset in (30, -30, 0):
        page.evaluate("""(value) => { const slider = document.getElementById('captionOffset');
            slider.value = value; slider.dispatchEvent(new Event('input', {bubbles: true})); }""", offset)
        preview = preview_of(f"caption_offset={offset}&")
        label = page.evaluate("document.getElementById('offsetValue').textContent")
        print(f"  offset {offset}: label={label}, preview px={preview['width']}, "
              f"src={preview['src'].split('caption_offset=')[-1]}")
    page.screenshot(path=str(OUT / "caption-position-top-offset.png"))
    # the preview the export uses: caption ink really moves to the chosen third, checked
    # in the browser with a canvas so no extra Python packages are needed
    clip_id = page.evaluate("document.querySelector('.clip').dataset.id")
    job_for_preview = page.evaluate("clipJob")
    report = page.evaluate("""async ([url, job, clip]) => {
        const pixelsOf = async (query) => {
            const response = await fetch(`${url}/clips/${job}/preview?clip=${clip}&${query}`);
            const bitmap = await createImageBitmap(await response.blob());
            const canvas = document.createElement('canvas');
            canvas.width = bitmap.width; canvas.height = bitmap.height;
            canvas.getContext('2d').drawImage(bitmap, 0, 0);
            return {canvas, data: canvas.getContext('2d').getImageData(0, 0, canvas.width, canvas.height).data};
        };
        const bare = await pixelsOf('captions=none');
        const changedRows = (image) => {
            const rows = [];
            for (let row = 0; row < image.canvas.height; row++) {
                for (let column = 0; column < image.canvas.width; column += 3) {
                    const index = (row * image.canvas.width + column) * 4;
                    const difference = Math.abs(image.data[index] - bare.data[index])
                        + Math.abs(image.data[index + 1] - bare.data[index + 1]);
                    if (difference > 60) { rows.push(row); break; }
                }
            }
            return rows;
        };
        const results = {};
        for (const position of ['top', 'middle', 'bottom']) {
            const image = await pixelsOf(`captions=clean&caption_position=${position}&caption_offset=0`);
            const rows = changedRows(image);
            results[position] = {width: image.canvas.width, height: image.canvas.height,
                                 top: Math.min(...rows), bottom: Math.max(...rows)};
        }
        const pushed = await pixelsOf('captions=clean&caption_position=bottom&caption_offset=30');
        const rows = changedRows(pushed);
        results['bottom+30'] = {width: pushed.canvas.width, height: pushed.canvas.height,
                                top: Math.min(...rows), bottom: Math.max(...rows)};
        return results;
    }""", [URL, job_for_preview, clip_id])
    third = max(1, report["top"]["height"] // 3)
    for position, expected in (("top", 1), ("middle", 2), ("bottom", 3)):
        caption = report[position]
        centre = (caption["top"] + caption["bottom"]) / 2.0
        print(f"  preview {position}: {caption['width']}x{caption['height']}, bright caption rows "
              f"{caption['top']}-{caption['bottom']}, centre {centre:.0f} -> third {int(centre / third) + 1} "
              f"(expected {expected})")
        assert int(centre / third) + 1 == expected, f"{position} caption is not in the {expected} third"
    pushed = report["bottom+30"]
    print(f"  bottom +30%: rows {pushed['top']}-{pushed['bottom']} of {pushed['height']} "
          f"(raised {report['bottom']['top'] - pushed['top']} px, still inside the frame: {pushed['bottom'] < pushed['height']})")
    assert pushed["bottom"] < pushed["height"] and pushed["top"] > 0
    page.click(".position-chip[data-position='auto']")
    page.wait_for_timeout(2000)
    print("back to auto, offset control hidden:", page.evaluate("document.getElementById('offsetControl').hidden"))

    # ---------- caption editor ----------
    page.click(".clip:first-child .captions summary")
    page.wait_for_selector(".clip:first-child .caption-line", timeout=20000)
    page.wait_for_timeout(1200)
    rows = page.evaluate("""() => Array.from(document.querySelectorAll('.clip:first-child .caption-line')).map(r => ({
        id: r.dataset.id, time: r.querySelector('.cap-time').textContent,
        text: r.querySelector('.cap-text').value.slice(0, 42),
        edited: r.classList.contains('edited'), deleted: r.classList.contains('deleted')}))""")
    print(f"caption lines: {len(rows)}", rows[:3])
    assert rows, "the caption editor rendered no lines"

    page.fill(".clip:first-child .caption-line .cap-text", "Zanzibar is the word whisper misheard")
    saved = ""
    for _ in range(30):
        saved = page.evaluate("document.querySelector('.clip:first-child .cap-save').textContent")
        if saved.strip().lower().startswith("saved"):
            break
        page.wait_for_timeout(300)
    print("save indicator:", saved)
    page.wait_for_timeout(1200)
    print("after edit:", page.evaluate("""() => { const r = document.querySelector('.clip:first-child .caption-line');
        return {edited: r.classList.contains('edited'), dot: Boolean(r.querySelector('.cap-dot')),
                count: document.querySelector('.clip:first-child .cap-count').textContent}; }"""),
          "| preview:", preview_of("edits=1")["src"].split("?")[1])

    # the time chip seeks the player to that line, and the playing line is highlighted
    page.click(".clip:first-child .caption-line .cap-time")
    page.wait_for_timeout(2500)
    print("time chip seek:", page.evaluate("""() => { const v=document.getElementById('sourceVideo');
        return {currentTime: Math.round(v.currentTime*100)/100, paused: v.paused,
               range: document.getElementById('playerRange').textContent}; }"""))
    print("highlighted while playing:", page.evaluate("""() => Array.from(document.querySelectorAll('.clip:first-child .caption-line'))
        .filter(r => r.classList.contains('now')).map(r => r.dataset.id)"""))
    page.click("#stopPlayer")

    # delete a line, then restore it
    page.click(".clip:first-child .caption-line:nth-child(2) .cap-del")
    page.wait_for_timeout(1800)
    print("after delete:", page.evaluate("""() => { const r=document.querySelector('.clip:first-child .caption-line:nth-child(2)');
        return {deleted: r.classList.contains('deleted'), button: r.querySelector('.cap-del').textContent,
                burned: [...document.querySelectorAll('.clip:first-child .caption-line')].length}; }"""))
    page.click(".clip:first-child .caption-line:nth-child(2) .cap-del")
    page.wait_for_timeout(1800)
    print("after restore:", page.evaluate("""() => { const r=document.querySelector('.clip:first-child .caption-line:nth-child(2)');
        return {deleted: r.classList.contains('deleted'), text: r.querySelector('.cap-text').value.slice(0, 30)}; }"""))

    # keyboard: Enter commits the line, Esc closes the section
    page.focus(".clip:first-child .caption-line .cap-text")
    page.keyboard.press("Enter")
    page.wait_for_timeout(900)
    page.keyboard.press("Escape")
    print("Esc closed the section:", not page.evaluate("document.querySelector('.clip:first-child .captions').open"))
    page.click(".clip:first-child .captions summary")
    page.wait_for_timeout(1200)

    # fix a word everywhere
    find = page.evaluate("""() => {
        for (const row of document.querySelectorAll('.clip:first-child .caption-line')) {
            if (!row.classList.contains('edited')) return row.querySelector('.cap-text').value.split(' ')[0];
        }
        return 'the';
    }""")
    page.click("#fixWord summary")
    page.fill("#fixFind", find)
    page.fill("#fixReplace", "Kubernetes")
    page.click("#fixApply")
    page.wait_for_timeout(2500)
    print("fix everywhere: find", repr(find), "->", page.evaluate("document.getElementById('fixResult').textContent"),
          "| first line now:", page.evaluate("document.querySelector('.clip:first-child .caption-line .cap-text').value")[:40])
    assert int(page.evaluate("document.getElementById('fixResult').textContent").split()[0]) > 0, "nothing replaced"
    all_lines = page.evaluate("Array.from(document.querySelectorAll('.clip:first-child .caption-line .cap-text')).map(i => i.value).join(' ')")
    print("lines after fix-everywhere:", all_lines[:80])
    assert "Kubernetes" in all_lines, "the whole-job replacement did not reach the card"

    # injection: ASS override braces typed into a line must render as literal text.
    # Compare the same frame placed at the bottom vs the top: if the typed {\an8} were
    # honoured, the two renders would land in the same place.
    page.fill(".clip:first-child .caption-line .cap-text", r"{\an8} {\fscx300} Zanzibar")
    page.wait_for_timeout(2500)
    ink = page.evaluate("""async ([url, job, clip, start, end]) => {
        const pixelsOf = async (query) => {
            const response = await fetch(`${url}/clips/${job}/preview?clip=${clip}&${query}&start=${start}&end=${end}`);
            const bitmap = await createImageBitmap(await response.blob());
            const canvas = document.createElement('canvas');
            canvas.width = bitmap.width; canvas.height = bitmap.height;
            canvas.getContext('2d').drawImage(bitmap, 0, 0);
            return {canvas, data: canvas.getContext('2d').getImageData(0, 0, canvas.width, canvas.height).data};
        };
        const bottom = await pixelsOf('captions=clean&caption_position=bottom');
        const top = await pixelsOf('captions=clean&caption_position=top');
        const rows = [];
        for (let row = 0; row < bottom.canvas.height; row++) {
            for (let column = 0; column < bottom.canvas.width; column += 3) {
                const index = (row * bottom.canvas.width + column) * 4;
                const difference = Math.abs(bottom.data[index] - top.data[index])
                    + Math.abs(bottom.data[index + 1] - top.data[index + 1]);
                if (difference > 60) { rows.push(row); break; }
            }
        }
        return {height: bottom.canvas.height, top: Math.min(...rows), bottom: Math.max(...rows)};
    }""", [URL, page.evaluate("clipJob"), page.evaluate("document.querySelector('.clip:first-child').dataset.id"),
            page.evaluate("Number(document.querySelector('.clip:first-child').dataset.start)"),
            page.evaluate("Number(document.querySelector('.clip:first-child').dataset.end)")])
    print("escaped override check: caption ink rows", ink["top"], "-", ink["bottom"], "of", ink["height"])
    assert ink["bottom"] - ink["top"] > 0.4 * ink["height"], \
        "the bottom and top renders landed in the same place - a typed ASS override was honoured"
    print("line text stored:", page.evaluate("document.querySelector('.clip:first-child .caption-line .cap-text').value")[:40])
    assert r"{\an8}" in page.evaluate("document.querySelector('.clip:first-child .caption-line .cap-text').value"), "user text was not kept literally"

    # reset the captions on this card
    page.click(".clip:first-child .cap-reset")
    page.wait_for_timeout(2500)
    print("after reset:", page.evaluate("""() => ({save: document.querySelector('.clip:first-child .cap-save').textContent,
        edited: document.querySelectorAll('.clip:first-child .caption-line.edited').length,
        otherCard: document.querySelectorAll('.clip:nth-child(2) .caption-line.edited').length})"""))
    page.screenshot(path=str(OUT / "caption-editor-1280.png"))

    # aspect and framing: chips, crop-window overlay on each card, manual focus slider
    ratios = page.evaluate("""() => Array.from(document.querySelectorAll('.aspect-chip')).map(c => ({
        aspect: c.dataset.aspect, label: c.querySelector('span:last-child').textContent,
        pressed: c.getAttribute('aria-pressed'),
        glyph: (() => { const r = c.querySelector('.ratio').getBoundingClientRect();
                        return `${Math.round(r.width)}x${Math.round(r.height)}`; })()}))""")
    print("aspect chips:", ratios)
    page.click(".aspect-chip[data-aspect='9:16']")
    page.wait_for_timeout(4000)
    print("after 9:16:", page.evaluate("[aspect, framing]"),
          "| overlays:", page.evaluate("""() => Array.from(document.querySelectorAll('.crop-box')).map(b => ({
              hidden: b.hidden, left: b.style.left, top: b.style.top, width: b.style.width, height: b.style.height}))"""))
    print("framing hint:", page.evaluate("document.getElementById('framingHint').textContent")[:90])
    page.click(".framing-chip[data-framing='manual']")
    page.wait_for_timeout(1500)
    print("focus sliders visible:", page.evaluate("Array.from(document.querySelectorAll('.clip .focus')).map(f=>f.hidden)"))
    page.evaluate("""() => { const slider = document.querySelector('.clip .focus-x');
        slider.value = 0; slider.dispatchEvent(new Event('input', {bubbles: true})); }""")
    page.wait_for_timeout(2500)
    print("focus left:", page.evaluate("""() => Array.from(document.querySelectorAll('.crop-box')).map(b => b.style.left)"""),
          "| chip preview:", preview_of("focus_x=0")["src"].split('?')[1])
    page.evaluate("""() => { const slider = document.querySelector('.clip .focus-x');
        slider.value = 100; slider.dispatchEvent(new Event('input', {bubbles: true})); }""")
    page.wait_for_timeout(2500)
    print("focus right:", page.evaluate("""() => Array.from(document.querySelectorAll('.crop-box')).map(b => ({left: b.style.left, width: b.style.width}))"""))
    page.click(".aspect-chip[data-aspect='1:1']")
    page.click(".framing-chip[data-framing='center']")
    page.wait_for_timeout(3000)
    print("square centre:", page.evaluate("document.querySelector('.crop-box').style.width"),
          page.evaluate("document.querySelector('.crop-box').style.left"))
    page.click(".aspect-chip[data-aspect='9:16']")
    page.click(".framing-chip[data-framing='smart']")
    page.wait_for_timeout(3000)
    print("back to 9:16 smart:", page.evaluate("[aspect, framing, captionStyle]"))

    # export the kept clips
    page.click("#exportButton")
    page.wait_for_selector(".cut-status.ok", timeout=60000)
    page.wait_for_selector("#zipLink:not([hidden])", timeout=60000)
    print("export progress:", page.evaluate("document.getElementById('exportProgress').textContent"))
    file_url = page.evaluate("document.querySelector('.cut-status.ok a').href")
    body = page.request.get(file_url).body()
    names = page.evaluate("Array.from(document.querySelectorAll('.cut-status.ok a')).map(a=>a.getAttribute('href'))")
    print("exported mp4:", file_url, len(body), "bytes, ftyp in header:", b"ftyp" in body[:12], "| files:", names)
    srt_links = [href for href in names if "/srt/" in href]
    print("srt sidecars linked:", srt_links)
    if srt_links:
        srt_text = page.request.get(URL + srt_links[0]).text()
        print("srt sample:", srt_text[:140].replace("\n", " | "))
    Path(OUT / "exported-with-captions.mp4").write_bytes(body)
    print("saved the captioned export to", OUT / "exported-with-captions.mp4")
    zip_url = page.evaluate("document.getElementById('zipLink').href")
    blob = page.request.get(zip_url).body()
    Path("/tmp/vidoc-export.zip").write_bytes(blob)
    with zipfile.ZipFile("/tmp/vidoc-export.zip") as archive:
        print("zip:", zip_url, len(blob), "bytes, entries:", archive.namelist(),
              "| stored uncompressed:", all(item.compress_type == zipfile.ZIP_STORED for item in archive.infolist()))

    # the split is real: this app has no tabs and no documentation endpoints
    expected_from = len(errors)
    for path in ("/convert", "/retry/whatever", "/download/whatever/markdown"):
        status = page.evaluate(f"(async () => (await fetch('{path}')).status)()")
        print(f"docs endpoint {path} on the clips app ->", status)
        assert status == 404, f"the clips app still serves {path} ({status})"
    page.wait_for_timeout(300)
    probes = errors[expected_from:]
    assert len(probes) == 3 and all("404" in text for text in probes), probes
    del errors[expected_from:]        # the console reports those three on purpose

    # history lists the clip run
    runs = page.evaluate("Array.from(document.querySelectorAll('.run')).map(r => r.textContent.replace(/\\s+/g,' ').trim())")
    print("recent runs:", runs[:2])
    assert runs, "the finished run is not listed"
    assert page.url.endswith("?job=" + job), "a refresh would lose the run"

    # settings: a save really sticks, whatever the container was started with
    page.click("#settingsButton")
    page.fill("#clip_chunk_chars", "5000") if page.is_visible("#clip_chunk_chars") else page.evaluate(
        "document.getElementById('clip_chunk_chars').value = '5000'")
    page.select_option("#whisper_model", "small")
    page.click("#saveSettings")
    page.wait_for_selector("#toast:not([hidden])")
    saved = page.evaluate("(async () => (await fetch('/settings')).json())()")
    assert (saved["whisper_model"], saved["clip_chunk_chars"]) == ("small", 5000), saved
    page.evaluate("""async (model) => { const body = new FormData();
        for (const [key, value] of Object.entries(model)) body.append(key, value);
        await fetch('/settings', {method: 'POST', body}); }""", {**saved, "whisper_model": "tiny", "clip_chunk_chars": "6000"})

    ratios, bad = token_report(page)
    print("contrast 1280 light:", ratios, "AA failures:", bad or "none")
    pickers = page.evaluate("""() => Array.from(document.querySelectorAll('.aspect-chip, .framing-chip, .caption-chip, .position-chip, .cap-time, .cap-del, .cap-text, .cap-save, .fix-result, .fix-word label'))
        .map(c => {
            const s = getComputedStyle(c);
            let node = c, bg = s.backgroundColor;
            while (bg === 'transparent' || bg.startsWith('rgba(0, 0, 0, 0)')) {
                node = node.parentElement;
                if (!node) break;
                bg = getComputedStyle(node).backgroundColor;
            }
            return [c.className, s.color, bg];
        })""")
    picker_contrast = {f"{name} text {color} on {bg}": contrast(color, bg) for name, color, bg in pickers}
    print("picker contrast:", picker_contrast,
          "AA failures:", [key for key, value in picker_contrast.items() if value < 4.5] or "none")

    for width, height in ((1280, 1000), (375, 1400)):
        for scheme in ("light", "dark"):
            shot = browser.new_page(viewport={"width": width, "height": height}, color_scheme=scheme)
            shot.goto(URL + "?job=" + job, wait_until="networkidle")
            shot.wait_for_selector(".clip", timeout=30000)
            shot.click(".clip:first-child .captions summary")
            shot.wait_for_selector(".caption-line", timeout=20000)
            shot.wait_for_timeout(1500)
            ratios, bad = token_report(shot)
            layout = shot.evaluate("""() => { const card = document.querySelector('.clip:first-child');
                const rows = [...card.querySelectorAll('.caption-line')];
                return {rows: rows.length, cardWidth: Math.round(card.getBoundingClientRect().width),
                        inputWidth: Math.round(card.querySelector('.cap-text').getBoundingClientRect().width),
                        pageOverflow: document.documentElement.scrollWidth > innerWidth,
                        exportVisible: exportButton.getBoundingClientRect().bottom <= innerHeight,
                        overflow: rows.some(r => r.getBoundingClientRect().right > card.getBoundingClientRect().right + 1)}; }""")
            print(f"{width}px {scheme}: AA {'all pass' if not bad else 'FAIL ' + str(bad)}",
                  "| cards:", shot.evaluate("document.querySelectorAll('.clip').length"),
                  "| caption editor:", layout)
            assert not bad and not layout["overflow"] and not layout["pageOverflow"] and layout["exportVisible"], layout
            shot.screenshot(path=str(OUT / f"clips-{width}-{scheme}.png"), full_page=True)
            shot.close()

    settings = browser.new_page(viewport={"width": 1280, "height": 1000})
    settings.goto(URL, wait_until="networkidle")
    settings.click("#settingsButton")
    settings.wait_for_selector(".drawer.open")
    print("clip_chunk_chars value:", settings.evaluate("document.getElementById('clip_chunk_chars').value"),
          "| names_terms:", settings.evaluate("document.getElementById('names_terms').value"),
          "| helper:", settings.evaluate("document.getElementById('names_terms').closest('.control').querySelector('.helper').textContent")[:80])
    settings.screenshot(path=str(OUT / "settings-advanced-1280.png"), full_page=True)
    settings.close()

    print("ids:", sorted(set(page.evaluate("Array.from(document.querySelectorAll('[id]')).map(e=>e.id)"))))
    print("console/page errors:", errors or "none")
    browser.close()
    assert not errors, errors
    print("PASS: clips search, preview, trim, captions, shapes, export and settings")
