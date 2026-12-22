from __future__ import annotations

import json

from fastapi import FastAPI

app = FastAPI()

DOC = """# How to enable two-factor sign-in

## Step 1
Open the dashboard and click the gear in the top right.
![gear icon](crop:F0R1)

## Step 2
Read the Account, Security and Billing entries in the settings panel.
![settings panel](crop:F1R2)

## Step 3
Tick Enable two-factor and press Apply.
![two-factor option](crop:F2R2)

## Step 4
Type the six digit code shown on your phone.
![code dialog](crop:F3R2)

## Step 5
Check the Saved toast at the bottom left to confirm.
![saved toast](crop:F4R2)

## Notes
- The code expires in five minutes.
- Rollback: uncheck Enable two-factor in the same panel.
"""


@app.post("/chat/completions")
@app.post("/v1/chat/completions")
def completions(payload: dict):
    text = DOC if payload.get("model") != "fail" else "no crops here"
    return {"choices": [{"message": {"content": text}}]}


if __name__ == "__main__":
    print(json.dumps({"ok": True}))
