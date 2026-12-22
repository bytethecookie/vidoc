"""Whisper transcription.

`word_timestamps=True` gives per-word timings, which is what the burned-in captions need.
Everything degrades gracefully: a model that does not return words, `whisper_model none`,
or an old transcript file without a `words` key all end up with `Segment.words == []` and
vidoc spreads the segment duration over its words instead.
"""
from __future__ import annotations

import os
import subprocess

import numpy as np


class Segment:
    def __init__(self, start: float, end: float, text: str, words=None):
        self.start = start
        self.end = end
        self.text = text
        # [(start, end, word), ...] - empty when the model gave no word timings
        self.words = list(words or [])

    def as_dict(self) -> dict:
        return {"start": self.start, "end": self.end, "text": self.text, "words": self.words}


def _audio(video: str) -> np.ndarray:
    """Decode to 16 kHz mono float without depending on PyAV."""
    proc = subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", video,
         "-f", "s16le", "-ac", "1", "-ar", "16000", "-"],
        capture_output=True,
    )
    if proc.returncode != 0 or not proc.stdout:
        return np.zeros(1, dtype=np.float32)
    return np.frombuffer(proc.stdout, dtype=np.int16).astype(np.float32) / 32768.0


def transcribe(video: str, settings) -> list[Segment]:
    if settings.whisper_model == "none":
        return []
    from faster_whisper import WhisperModel

    model = WhisperModel(settings.whisper_model, device=settings.whisper_device,
                         compute_type=settings.compute_type)
    # Names & terms nudges Whisper towards the right spelling of proper nouns. It only
    # affects a NEW transcription: a cached transcript on disk is reused as it was.
    prompt = str(getattr(settings, "names_terms", "") or "").strip() or None
    segments, _info = model.transcribe(_audio(video), beam_size=1, vad_filter=True,
                                       word_timestamps=True, initial_prompt=prompt)
    out = []
    for segment in segments:
        text = segment.text.strip()
        if not text:
            continue
        words = []
        try:
            for word in segment.words:
                token = str(getattr(word, "word", "")).strip()
                if token:
                    words.append((round(float(word.start), 3), round(float(word.end), 3), token))
        except (AttributeError, TypeError, ValueError):
            words = []  # this build/model has no word timings - captions fall back
        out.append(Segment(segment.start, segment.end, text, words))
    return out
