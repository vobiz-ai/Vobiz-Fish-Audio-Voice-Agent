"""sip_watchdog.py: hang up Fish Audio agent calls where nobody has spoken for too long.

Fish's agent platform has no silence handling: a caller who goes quiet keeps the line open (and billed)
until `conversation.max_duration_seconds`. This watches your agent's active sessions through the API and
ends any session whose last message is older than SILENCE_END_S, with POST /v1/agent/sessions/{id}/end.

    python sip_watchdog.py              # runs until stopped (Ctrl+C)
    python sip_watchdog.py --dry-run    # logs what it would end, ends nothing
    python sip_watchdog.py --once       # one pass, then exit

Needs FISH_API_KEY and FISH_AGENT_ID in .env. Settings: SILENCE_END_S (default 25), WATCHDOG_POLL_S (3).

Limits: Fish stores a message when it finishes, so the clock starts at the end of the last message. It
cannot make the agent ask "are you still there?" first (the API has no way to inject speech), so the
call is simply ended. Keep SILENCE_END_S above the longest reply you expect the agent to speak.
"""
from __future__ import annotations

import argparse
import logging
import os
import time
from datetime import datetime, timezone
from pathlib import Path

import requests
from dotenv import load_dotenv

log = logging.getLogger("watchdog")
API = "https://api.fish.audio/v1/agent"


def parse(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def idle_seconds(session: dict, now: datetime) -> float:
    """Seconds since the last message in the session (or since it started, if there is none yet)."""
    stamps = [parse(i["created_at"]) for i in session.get("items", []) if i.get("created_at")]
    last = max(stamps) if stamps else parse(session.get("started_at") or session["created_at"])
    return (now - last).total_seconds()


def run_once(headers: dict, agent_id: str, limit_s: float, dry_run: bool, ended: set[str]) -> None:
    r = requests.get(f"{API}/sessions", headers=headers, timeout=15,
                     params={"agent_id": agent_id, "status": "active", "page_size": 50})
    r.raise_for_status()
    now = datetime.now(timezone.utc)
    for brief in r.json().get("sessions", []):
        sid = brief["session_id"]
        if sid in ended:
            continue
        s = requests.get(f"{API}/sessions/{sid}", headers=headers, timeout=15).json()
        if s.get("status") != "active":
            continue
        idle = idle_seconds(s, now)
        if idle < limit_s:
            continue
        if dry_run:
            log.info("[%s] silent for %d s: would end the call", sid, idle)
        else:
            e = requests.post(f"{API}/sessions/{sid}/end", headers=headers, timeout=15)
            log.info("[%s] silent for %d s: ended the call (HTTP %s)", sid, idle, e.status_code)
        ended.add(sid)


def main() -> None:
    load_dotenv(Path(__file__).parent / ".env")
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--once", action="store_true")
    args = ap.parse_args()
    key, agent = os.getenv("FISH_API_KEY", ""), os.getenv("FISH_AGENT_ID", "")
    if not key or not agent:
        raise SystemExit("Set FISH_API_KEY and FISH_AGENT_ID in .env")
    limit = float(os.getenv("SILENCE_END_S", "25"))
    poll = float(os.getenv("WATCHDOG_POLL_S", "3"))
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    headers = {"Authorization": f"Bearer {key}"}
    log.info("watching agent %s: ending calls silent for %d s%s", agent, limit,
             " (dry run)" if args.dry_run else "")
    ended: set[str] = set()
    while True:
        try:
            run_once(headers, agent, limit, args.dry_run, ended)
        except Exception as e:  # a network blip must not stop the watchdog
            log.warning("poll failed: %s", e)
        if args.once:
            return
        time.sleep(poll)


if __name__ == "__main__":
    main()
