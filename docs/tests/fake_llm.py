#!/usr/bin/env python3
"""Stand-in for any CLI the settings panel points at: reads the prompt on stdin and writes
Markdown on stdout. Proves the subprocess harness plumbing works without a model."""
import json
import re
import sys

raw = sys.stdin.read()
match = re.search(r"\{.*\}", raw, re.S)
if not match:
    sys.exit("no payload on stdin")
payload = json.loads(match.group(0))

print(f"# {payload['title']}\n")
for step in payload["steps"]:
    regions = [r for r in step["regions"] if r["text"]]
    print(f"## Step {step['number']} - {step['narration'][:70] or 'screen state'}")
    for region in regions[:2]:
        print(f"![{region['text'][:40]}](crop:{region['id']})")
    print()
