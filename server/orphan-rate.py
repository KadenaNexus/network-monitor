#!/usr/bin/env python3
"""24-hour orphan rate for nodes.kadena.ws.

A Chainweb node keeps every block header it has received, including blocks that lost a race
and were left off the main chain (orphans). On each chain the main chain has exactly one block
per height, so every extra header at a height is an orphan:

    orphan rate = (headers - heights) / headers, over the last 2,880 heights (about 24 hours)

The first run reads the whole window (about 200 requests, 2-3 minutes). Later runs re-read only
the newest RECHECK heights per chain, because a late orphan can still arrive for a recent height.

Output (OUT), plain text like the other /data files:
    line 1: orphan rate in percent, two decimals
    line 2: "<orphans> <blocks>" over the window, all chains
    then one "<chain> <orphans> <blocks>" line per chain
The file is only written once every chain covers the full window, and is replaced atomically.
Standard library only. Settings come from environment variables (see below).
"""
import json
import os
import sys
import tempfile
import time
import urllib.parse
import urllib.request

NODE = os.environ.get("NODE", "https://api.chainweb-community.org/chainweb/0.0/mainnet01").rstrip("/")
OUT = os.environ.get("OUT", "/home/zero/monitor/dist/data/orphans24h")
STATE = os.environ.get("STATE", os.path.join(os.environ.get("STATE_DIRECTORY", "/var/lib/kadena-orphans"), "state.json"))
WINDOW = int(os.environ.get("WINDOW", "2880"))    # heights per chain; one block per chain about every 30 s
RECHECK = int(os.environ.get("RECHECK", "120"))   # newest heights re-read on every run (about 1 hour)
UA = "KadenaNexus-orphan-rate/1 (+https://nodes.kadena.ws)"


def get(url, accept="application/json;blockheader-encoding=object", tries=3):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"Accept": accept, "User-Agent": UA})
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r)
        except Exception:
            if i == tries - 1:
                raise
            time.sleep(3 * (i + 1))


def heights(chain, lo, hi, step=200):
    """Count headers per height on one chain for lo..hi (inclusive).

    The public API sits behind several nodes, and a paging token ("next") from one node can
    404 on another (it names a block hash, which may be an orphan only the first node kept).
    So the range is read in small height slices that fit in one page (the node returns a "next"
    token even when a page is complete, so a FULL page is the overflow signal), and a slice that
    fills a page is split in half instead of being paged.
    """
    counts = {}
    a = lo
    while a <= hi:
        b = min(hi, a + step - 1)
        q = {"minheight": a, "maxheight": b, "limit": 1000}
        for attempt in range(6):
            page = get(f"{NODE}/chain/{chain}/header?{urllib.parse.urlencode(q)}")
            got = {int(h["height"]) for h in page.get("items", [])}
            # A lagging node behind the load balancer returns fewer heights; ask again.
            if len(got) >= b - a + 1 or len(page.get("items", [])) >= 1000:
                break
            time.sleep(2)
        if len(page.get("items", [])) >= 1000 and b > a:   # full page: may be cut off, split it
            step = max(1, (b - a + 1) // 2)
            continue
        for h in page.get("items", []):
            k = str(int(h["height"]))
            counts[k] = counts.get(k, 0) + 1
        a = b + 1
    return counts


def load_state():
    try:
        with open(STATE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"chains": {}}


def write_atomic(path, text):
    d = os.path.dirname(path) or "."
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".orphans.")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def main():
    cut = get(f"{NODE}/cut", accept="application/json")
    tips = {str(c): int(v["height"]) for c, v in cut["hashes"].items()}
    state = load_state()
    chains = state.setdefault("chains", {})
    rows, complete = [], True
    for c in sorted(tips, key=int):
        tip = tips[c]
        start = tip - WINDOW + 1
        s = chains.get(c) or {}
        counts = {k: v for k, v in (s.get("counts") or {}).items() if int(k) >= start}
        done = s.get("done")
        lo = start if done is None or done < start else max(start, min(done, tip) - RECHECK + 1)
        fresh = heights(c, lo, tip)
        if fresh:
            # If the node that answered was behind the cut, end this chain's window at the
            # newest height it actually returned, so the window stays complete.
            top = max(int(k) for k in fresh)
            if top < tip:
                tip, start = top, top - WINDOW + 1
                counts = {k: v for k, v in counts.items() if start <= int(k) <= tip}
        for k in [k for k in counts if int(k) >= lo]:
            del counts[k]
        counts.update(fresh)
        chains[c] = {"counts": counts, "done": tip}
        blocks, hs = sum(counts.values()), len(counts)
        if hs < WINDOW:
            complete = False
        rows.append((int(c), blocks - hs, blocks))
    os.makedirs(os.path.dirname(STATE) or ".", exist_ok=True)
    write_atomic(STATE, json.dumps(state, separators=(",", ":")))
    if not complete:
        print("window not yet complete on every chain; output not written", file=sys.stderr)
        return 0
    orphans, blocks = sum(r[1] for r in rows), sum(r[2] for r in rows)
    text = f"{100 * orphans / blocks:.2f}\n{orphans} {blocks}\n" + "".join(f"{c} {o} {b}\n" for c, o, b in rows)
    write_atomic(OUT, text)
    print(f"orphan rate {100 * orphans / blocks:.2f}% ({orphans} of {blocks} blocks)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
