#!/usr/bin/env python3
"""Fake model for the CLI harness used by the clips tests.

Reads the prompt on stdin (the clips prompt, with [mm:ss] transcript lines) and writes
deliberately messy JSON on stdout: prose before the array, a code fence, and a couple of
items that are out of range or overlapping so the cleaners in vidoc/clips.py have work to do.
No vendor, no network.
"""
import json
import re
import sys

raw = sys.stdin.read()
times = [(int(minutes), int(seconds)) for minutes, seconds in re.findall(r"\[(\d+):(\d+)\]", raw)]
if not times:
    print("[]")
    sys.exit(0)

start = times[0][0] * 60 + times[0][1]
end = times[-1][0] * 60 + times[-1][1]
clips = [
    {"start": start, "end": min(end, start + 45), "title": "Opening point", "hook": "the first thing said",
     "score": 88, "reason": "starts clean and ends on a pause"},
    {"start": start + 10, "end": start + 12, "title": "Too short", "hook": "cut mid sentence",
     "score": 40, "reason": "should be trimmed or dropped"},
    {"start": start, "end": start + 30, "title": "Overlaps the first pick", "hook": "duplicate",
     "score": 25, "reason": "should lose to the higher score"},
    {"start": end - 25, "end": end, "title": "Closing thought", "hook": "last thing said",
     "score": 72, "reason": "natural finish"},
]

print("Here are the clips I found:")
print("```json")
print(json.dumps(clips))
print("```")
print("(times are in seconds)")
