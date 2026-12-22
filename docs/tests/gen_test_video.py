from __future__ import annotations

import os
import subprocess
import sys
import tempfile

from PIL import Image, ImageDraw, ImageFont

FONT = ImageFont.load_default(size=40)

STEPS = [
    ("Open the dashboard in Chrome, then click the gear icon in the top right corner.",
     ["Acme Dashboard", "Settings gear"], "gear"),
    ("The settings panel opens on the right hand side of the screen.",
     ["Acme Dashboard", "Settings", "Account", "Security", "Billing"], "panel"),
    ("Tick Enable two-factor, then press Apply.",
     ["Acme Dashboard", "Settings", "Enable two-factor", "Apply"], "checkbox"),
    ("A dialog asks for the six digit code from your phone.",
     ["Acme Dashboard", "Enter code", "123456", "Confirm"], "dialog"),
    ("The Saved toast at the bottom left confirms the change.",
     ["Acme Dashboard", "Saved"], "toast"),
]


def make_frame(work: str, step_index: int, labels: list[str], focus: str) -> str:
    width, height = 1280, 720
    image = Image.new("RGB", (width, height), (246, 248, 250))
    draw = ImageDraw.Draw(image)

    draw.rectangle((0, 0, width, 56), fill=(31, 41, 51))
    draw.text((18, 12), labels[0] if labels else "Dashboard", fill=(255, 255, 255), font=FONT)

    if step_index > 0:
        draw.rectangle((980, 56, 1280, height), fill=(255, 255, 255))
        for i, label in enumerate(labels[1:], start=1):
            draw.text((1000, 80 + i * 60), label, fill=(20, 24, 28), font=FONT)

    if focus == "gear":
        draw.ellipse((1200, 16, 1240, 48), fill=(255, 200, 60))
    if focus == "checkbox":
        draw.rectangle((1000, 200, 1240, 260), outline=(70, 110, 160), width=2)
        draw.rectangle((1010, 240, 1060, 280), fill=(214, 62, 46))
    if focus == "dialog":
        draw.rectangle((380, 300, 900, 520), fill=(255, 255, 255), outline=(70, 110, 160), width=3)
        draw.text((560, 360), "123456", fill=(20, 24, 28), font=FONT)
    if focus == "toast":
        draw.rectangle((20, 640, 260, 700), fill=(46, 140, 90))
        draw.text((40, 650), "Saved", fill=(255, 255, 255), font=FONT)

    path = os.path.join(work, f"frame_{step_index:03d}.png")
    image.save(path)
    return path


def build(output: str) -> None:
    work = tempfile.mkdtemp(prefix="vidoc-test-")
    segments = []
    for index, (narration, labels, focus) in enumerate(STEPS):
        frame = make_frame(work, index, labels, focus)
        audio = os.path.join(work, f"speech_{index:03d}.wav")
        subprocess.run(["espeak-ng", "-w", audio, narration], check=True)
        duration = float(subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", audio],
            capture_output=True, text=True).stdout.strip())
        segment = os.path.join(work, f"segment_{index:03d}.mp4")
        subprocess.run(["ffmpeg", "-hide_banner", "-y", "-loop", "1", "-i", frame,
                        "-i", audio, "-t", str(duration + 0.4), "-r", "30",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", segment],
                       check=True)
        segments.append(segment)

    inputs = []
    for segment in segments:
        inputs += ["-i", segment]
    n = len(segments)
    filter_complex = "".join(f"[{i}:v][{i}:a]" for i in range(n)) + f"concat=n={n}:v=1:a=1[v][a]"
    subprocess.run(["ffmpeg", "-hide_banner", "-y", *inputs,
                    "-filter_complex", filter_complex, "-map", "[v]", "-map", "[a]",
                    "-r", "30", output], check=True)
    print(f"wrote {output}")


if __name__ == "__main__":
    build(sys.argv[1] if len(sys.argv) > 1 else "samples/demo.mp4")
