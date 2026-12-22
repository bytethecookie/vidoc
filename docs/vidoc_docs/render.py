from __future__ import annotations

import html
import os
import re

BULLET = r"^[-*]\s+"
HEADING = r"^(#{1,6})\s+(.*)$"
IMAGE = r"^!\[(.*)\]\((.*)\)$"


def parse_blocks(markdown: str) -> list[tuple[str, object]]:
    blocks: list[tuple[str, object]] = []
    for line in markdown.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        heading = re.match(HEADING, stripped)
        if heading:
            blocks.append(("heading", (len(heading.group(1)), heading.group(2))))
            continue
        image = re.match(IMAGE, stripped)
        if image:
            blocks.append(("image", (image.group(2), image.group(1)))
            )
            continue
        if re.match(BULLET, stripped):
            blocks.append(("bullet", re.sub(BULLET, "", stripped)))
            continue
        blocks.append(("para", stripped))
    return blocks


def safe_source(src: str) -> str:
    """Quote an attribute value and refuse anything that could execute."""
    stripped = str(src or "").strip()
    if stripped.lower().startswith(("javascript:", "data:text/html")):
        return ""
    return html.escape(stripped, quote=True)


def markdown_to_html(blocks, title: str, meta: str, embed: bool = False, base: str = "") -> str:
    import base64

    def image_source(src: str) -> str:
        if not embed:
            return src
        path = src if os.path.exists(src) else os.path.join(base, src)
        if not os.path.exists(path):
            return src
        with open(path, "rb") as handle:
            return "data:image/png;base64," + base64.b64encode(handle.read()).decode()
    parts: list[str] = []
    figure = 0
    open_list = False
    for kind, value in blocks:
        if kind == "image":
            if open_list:
                parts.append("</ul>")
                open_list = False
            src, alt = value
            figure += 1
            parts.append(f"<figure><img src=\"{safe_source(image_source(src))}\" alt=\"{html.escape(alt) if alt else f'Figure {figure}'}\">"
                         f"<figcaption>Figure {figure}: {html.escape(alt)}</figcaption></figure>")
            continue
        if kind == "bullet":
            if not open_list:
                parts.append("<ul>")
                open_list = True
            parts.append(f"<li>{html.escape(value)}</li>")
            continue
        if open_list:
            parts.append("</ul>")
            open_list = False
        if kind == "heading":
            level, text = value
            parts.append(f"<h{level}>{html.escape(text)}</h{level}>")
        else:
            parts.append(f"<p>{html.escape(value)}</p>")
    if open_list:
        parts.append("</ul>")
    return (f"<!doctype html><html><head><meta charset=\"utf-8\"><title>{html.escape(title)}</title>"
            f"<style>{CSS}</style></head><body>{chr(10).join(parts)}"
            f"<p class=\"meta\">{html.escape(meta)}</p></body></html>")


CSS = """
:root{
  --font:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif;
  --bg:#f5f7fb;--panel:#ffffff;--line:#dbe2ea;--ink:#172231;--muted:#57647a;--accent:#4f46e5;--link:#4f46e5;
  --radius:14px;--shadow-sm:0 1px 2px rgba(23,34,49,.06),0 10px 24px -12px rgba(23,34,49,.22);
}
@media (prefers-color-scheme: dark){
  :root{--bg:#0d1420;--panel:#14202e;--line:#2c3a4b;--ink:#e9eef6;--muted:#97a5b8;--accent:#4c5bd0;--link:#8492f2}
}
html{background:var(--bg)}
body{font-family:var(--font);max-width:900px;margin:28px auto;padding:0 18px;background:var(--bg);color:var(--ink);line-height:1.55}
h1{border-bottom:2px solid var(--line);padding-bottom:10px}
figure{margin:16px 0;background:var(--panel);border:1px solid var(--line);border-radius:var(--radius);padding:12px;box-shadow:var(--shadow-sm)}
figure img{max-width:100%;border:1px solid var(--line);border-radius:10px}
figcaption{font-size:13px;color:var(--muted);margin-top:6px}
ul{margin:12px 0;padding-left:22px}
a{color:var(--link)}
.meta{color:var(--muted);font-size:12.5px}
"""


def _abs(src: str, base: str) -> str:
    return src if os.path.exists(src) else os.path.join(base, src)


def write_docx(blocks, out_path: str, title: str, base: str) -> bool:
    try:
        from docx import Document
    except Exception:
        return False
    doc = Document()
    for kind, value in blocks:
        if kind == "heading":
            level, text = value
            doc.add_heading(text, level=min(level, 4))
        elif kind == "image":
            src, alt = value
            if os.path.exists(_abs(src, base)):
                doc.add_picture(_abs(src, base), width=doc.sections[0].page_width - doc.sections[0].left_margin * 2)
            caption = doc.add_paragraph(alt)
            caption.style = doc.styles["Caption"] if "Caption" in [s.name for s in doc.styles] else caption.style
        elif kind == "bullet":
            doc.add_paragraph(value, style="List Bullet")
        else:
            doc.add_paragraph(value)
    doc.save(out_path)
    return True


def write_pdf(blocks, out_path: str, title: str, base: str) -> bool:
    try:
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import getSampleStyleSheet
        from reportlab.lib.units import cm
        from reportlab.platypus import Image, Paragraph, SimpleDocTemplate, Spacer
    except Exception:
        return False
    styles = getSampleStyleSheet()
    story = [Paragraph(title, styles["Title"]), Spacer(1, 0.5 * cm)]
    figure = 0
    for kind, value in blocks:
        if kind == "heading":
            level, text = value
            story.append(Paragraph(text, styles["Heading2"] if level <= 2 else styles["Heading3"]))
        elif kind == "image":
            src, alt = value
            target = _abs(src, base)
            if os.path.exists(target):
                from PIL import Image as PILImage
                with PILImage.open(target) as probe:
                    pixel_width, pixel_height = probe.size
                limit = A4[0] - 4 * cm
                if pixel_width > limit:
                    pixel_height = pixel_height * limit / pixel_width
                    pixel_width = limit
                story.append(Image(target, width=pixel_width, height=pixel_height))
                figure += 1
            if alt:
                story.append(Paragraph(f"Figure {figure}: {alt}", styles["Italic"]))
        elif kind == "bullet":
            story.append(Paragraph(f"- {value}", styles["Normal"]))
        else:
            story.append(Paragraph(value, styles["Normal"]))
        story.append(Spacer(1, 0.4 * cm))
    SimpleDocTemplate(out_path, pagesize=A4).build(story)
    return True


def render_document(markdown: str, out_dir: str, frames, segments, formats=None) -> dict:
    lines = markdown.strip().splitlines()
    match = re.match(HEADING, lines[0]) if lines else None
    title = match.group(2) if match else "Documentation"
    blocks = parse_blocks(markdown)

    wanted = set(formats or ["markdown", "html", "pdf", "docx"])
    outputs: dict[str, str] = {}
    md_path = os.path.join(out_dir, "document.md")
    if "markdown" in wanted:
        with open(md_path, "w") as handle:
            handle.write(markdown)
        outputs["markdown"] = md_path

    html_path = os.path.join(out_dir, "document.html")
    meta = f"{len(frames)} key frames · {len(segments)} transcript segments"
    if "html" in wanted:
        with open(html_path, "w") as handle:
            handle.write(markdown_to_html(blocks, title, meta, embed=True, base=out_dir))
        outputs["html"] = html_path

    docx_path = os.path.join(out_dir, "document.docx")
    if "docx" in wanted and write_docx(blocks, docx_path, title, out_dir):
        outputs["docx"] = docx_path

    pdf_path = os.path.join(out_dir, "document.pdf")
    if "pdf" in wanted and write_pdf(blocks, pdf_path, title, out_dir):
        outputs["pdf"] = pdf_path

    return outputs
