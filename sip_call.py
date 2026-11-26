"""sip_call.py: place an outbound call from a Fish Audio agent through your Vobiz SIP trunk,
then print how the call went (dial status, SIP response, transcript).

    python sip_call.py --dry-run          # print the request, dial nothing
    python sip_call.py --to +91XXXXXXXXXX # dials: billed, rings a real phone

Needs FISH_API_KEY, FISH_AGENT_ID and FISH_SIP_PHONE_NUMBER_ID in .env (see docs/SIP-SETUP.md).
"""
import argparse
import json
import os
import sys
import time
import uuid
from pathlib import Path

import requests
from dotenv import load_dotenv

load_dotenv(Path(__file__).parent / ".env")
ap = argparse.ArgumentParser()
ap.add_argument("--to", default=os.getenv("TO_NUMBER", ""))
ap.add_argument("--dry-run", action="store_true")
args = ap.parse_args()

key = os.getenv("FISH_API_KEY", "")
agent, number_id = os.getenv("FISH_AGENT_ID", ""), os.getenv("FISH_SIP_PHONE_NUMBER_ID", "")
if not (key and agent and number_id):
    sys.exit("Set FISH_API_KEY, FISH_AGENT_ID and FISH_SIP_PHONE_NUMBER_ID in .env")
if not args.to or "X" in args.to.upper():
    sys.exit("Pass a real destination with --to (or set TO_NUMBER)")

H = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
body = {"agent_id": agent, "phone_number_id": number_id, "to_number": args.to}
print(json.dumps(body, indent=2))
if args.dry_run:
    sys.exit("--dry-run: nothing was dialled.")

r = requests.post("https://api.fish.audio/v1/agent/phone-calls", json=body, timeout=30,
                  headers={**H, "Idempotency-Key": str(uuid.uuid4())})
print("HTTP", r.status_code, r.text[:300])
r.raise_for_status()
sid = r.json()["session_id"]
for _ in range(40):  # up to ~2 minutes
    time.sleep(3)
    s = requests.get(f"https://api.fish.audio/v1/agent/sessions/{sid}", headers=H, timeout=30).json()
    print({k: s.get(k) for k in ("status", "dial_status", "dial_sip_status", "dial_sip_reason", "duration_seconds") if k in s})
    if s.get("status") in ("ended", "completed", "failed") or s.get("dial_status") not in (None, "queued", "ringing", "dialing"):
        if s.get("status") in ("ended", "completed", "failed"):
            break
