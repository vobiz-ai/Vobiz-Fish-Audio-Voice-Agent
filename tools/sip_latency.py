"""sip_latency.py: time caller-stops -> agent-speaks from a Fish Audio session recording.

    python tools/sip_latency.py SESSION_ID            # downloads both tracks with FISH_API_KEY
    python tools/sip_latency.py --files user.ogg agent.ogg

Fish's session log has no per-turn timing, but its recording has one audio track per speaker on a
shared clock. We find speech segments in each track (energy over an adaptive noise floor), then for
every caller segment report the gap to the next agent segment. A caller turn ends after a pause, so
`--merge-ms` joins segments closer than that. Needs: pip install soundfile numpy requests python-dotenv
"""
from __future__ import annotations

import argparse
import os
import sys
import tempfile
from pathlib import Path

import numpy as np
import soundfile as sf

FRAME_MS = 20


def segments(path: str, merge_ms: int, min_ms: int):
    data, sr = sf.read(path)
    if data.ndim > 1:
        data = data.mean(axis=1)
    n = int(sr * FRAME_MS / 1000)
    frames = data[: len(data) // n * n].reshape(-1, n)
    rms = np.sqrt((frames ** 2).mean(axis=1))
    floor = np.percentile(rms, 20)
    thresh = max(floor * 4, rms.max() * 0.03)
    speech = rms > thresh
    segs, start = [], None
    for i, s in enumerate(speech):
        if s and start is None:
            start = i
        elif not s and start is not None:
            segs.append([start, i]); start = None
    if start is not None:
        segs.append([start, len(speech)])
    merged = []
    gap = merge_ms // FRAME_MS
    for a, b in segs:
        if merged and a - merged[-1][1] <= gap:
            merged[-1][1] = b
        else:
            merged.append([a, b])
    return [(a * FRAME_MS / 1000, b * FRAME_MS / 1000) for a, b in merged if (b - a) * FRAME_MS >= min_ms]


def analyse(user_path: str, agent_path: str, merge_ms: int = 700, min_ms: int = 250):
    """One latency per agent reply: from the caller's last speech before it to the reply's first sound.
    An agent segment that follows another agent segment with no caller speech in between is the same
    reply continuing (a pause inside a sentence), so it is skipped."""
    user, agent = segments(user_path, merge_ms, min_ms), segments(agent_path, 600, min_ms)
    rows = []
    prev_end = 0.0
    for a_start, a_end in agent:
        ends = [ue for _, ue in user if prev_end < ue <= a_start + 0.05]
        if ends and a_start - max(ends) < 10:
            rows.append((max(ends), a_start, (a_start - max(ends)) * 1000))
        prev_end = a_end
    return user, agent, rows


def fetch(session_id: str, out: Path) -> tuple[str, str]:
    import requests
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
    h = {"Authorization": "Bearer " + os.environ["FISH_API_KEY"]}
    r = requests.get(f"https://api.fish.audio/v1/agent/sessions/{session_id}/recording", headers=h, timeout=30).json()
    paths = {}
    for t in r["tracks"]:
        p = out / f"{t['role']}.ogg"
        p.write_bytes(requests.get(t["url"], timeout=60).content)
        paths[t["role"]] = str(p)
    return paths["user"], paths["agent"]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("session", nargs="?")
    ap.add_argument("--files", nargs=2, metavar=("USER", "AGENT"))
    ap.add_argument("--merge-ms", type=int, default=700)
    args = ap.parse_args()
    if args.files:
        u, a = args.files
    elif args.session:
        u, a = fetch(args.session, Path(tempfile.mkdtemp()))
    else:
        sys.exit("Give a session id or --files user.ogg agent.ogg")
    user, agent, rows = analyse(u, a, args.merge_ms)
    print(f"caller segments: {len(user)}, agent segments: {len(agent)}")
    for i, (ue, as_, ms) in enumerate(rows, 1):
        print(f"  turn {i}: caller stopped {ue:5.1f}s -> agent speaks {as_:5.1f}s  = {ms:5.0f} ms")
    if rows:
        v = sorted(r[2] for r in rows)
        print(f"median {v[len(v) // 2]:.0f} ms, worst {v[-1]:.0f} ms over {len(v)} turns")


if __name__ == "__main__":
    main()
