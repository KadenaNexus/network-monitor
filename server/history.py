#!/usr/bin/env python3
"""Rolling 7-day history for the nodes.kadena.ws sparklines.

Every run (every 10 minutes) appends one point and keeps the last 7 days (1,008 points):
    tps   transactions per second over the newest 10 minutes of blocks (GraphQL indexer)
    bt    average block time over the newest 20 blocks on each chain, in seconds (Chainweb node)
    hr    network hashrate from the newest block's difficulty on each chain, in H/s (Chainweb node)
    ttfc  median time to first confirmation in seconds, from the site's own /data/ttfc file
A value that cannot be read this run is stored as null, so one failing source never stops the others.

Output (OUT): {"t": [unix seconds...], "tps": [...], "bt": [...], "hr": [...], "ttfc": [...]}
written atomically. Standard library only. Settings come from environment variables (see below).
"""
import base64
import calendar
import json
import os
import sys
import tempfile
import time
import urllib.request

NODE = os.environ.get("NODE", "https://api.chainweb-community.org/chainweb/0.0/mainnet01").rstrip("/")
# Indexers tried in order (comma-separated): Kadena Nexus's own first, chaddex as backup.
GQLS = [u.strip() for u in os.environ.get("GQL", "https://kadenascan.com/api/public/graphql,https://graphql.chaddex.com/graphql/v0").split(",") if u.strip()]
DATA = os.environ.get("DATA", "/home/zero/monitor/dist/data")
OUT = os.environ.get("OUT", os.path.join(DATA, "history.json"))
KEEP = int(os.environ.get("KEEP", str(7 * 24 * 6)))   # points kept: 7 days at one point every 10 minutes
WINDOW = 600                                           # seconds of blocks for tps
SPAN = 20                                              # blocks per chain for bt
UA = "KadenaNexus-history/1 (+https://nodes.kadena.ws)"
KEYS = ("tps", "bt", "hr", "ttfc")


def get(url, data=None, accept="application/json"):
    headers = {"Accept": accept, "User-Agent": UA}
    if data is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(data).encode()
    for i in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data, headers), timeout=30) as r:
                return json.load(r)
        except Exception:
            if i == 2:
                raise
            time.sleep(3 * (i + 1))


def gql(q):
    """Ask each indexer in turn; the first one that answers with data wins."""
    last = None
    for url in GQLS:
        try:
            d = get(url, {"query": q})
            if d.get("errors") or not d.get("data"):
                raise RuntimeError(str(d.get("errors") or "no data")[:200])
            return d["data"]
        except Exception as e:
            last = e
    raise last


def iso(s):
    return calendar.timegm(time.strptime(s[:19], "%Y-%m-%dT%H:%M:%S"))


def tps():
    """Transactions in the newest WINDOW seconds of block time, divided by WINDOW."""
    after, rows = None, []
    for _ in range(40):
        a = f', after: "{after}"' if after else ""
        q = "{ blocksFromDepth(minimumDepth: 0, first: 50%s) { pageInfo { endCursor hasNextPage } edges { node { creationTime transactions { totalCount } } } } }" % a
        d = gql(q)["blocksFromDepth"]
        rows += [(iso(e["node"]["creationTime"]), int(e["node"]["transactions"]["totalCount"])) for e in d["edges"]]
        newest = max(t for t, _ in rows)
        if min(t for t, _ in rows) < newest - WINDOW or not d["pageInfo"]["hasNextPage"]:
            break
        after = d["pageInfo"]["endCursor"]
    newest = max(t for t, _ in rows)
    return round(sum(n for t, n in rows if t > newest - WINDOW) / WINDOW, 4)


def work(target_b64):
    b = base64.urlsafe_b64decode(target_b64 + "=" * (-len(target_b64) % 4))
    t = int.from_bytes(b, "little")
    return (1 << 256) / t if t else None


def chain_stats():
    """Block time over the newest SPAN blocks per chain, and hashrate from each chain's newest difficulty."""
    cut = get(f"{NODE}/cut")["hashes"]
    obj = "application/json;blockheader-encoding=object"
    bts, hr = [], 0.0
    for c, v in cut.items():
        tip = get(f"{NODE}/chain/{c}/header/{v['hash']}", accept=obj)
        old = get(f"{NODE}/chain/{c}/header?minheight={v['height'] - SPAN}&maxheight={v['height'] - SPAN}", accept=obj)["items"]
        if old:
            bts.append((tip["creationTime"] - min(x["creationTime"] for x in old)) / 1e6 / SPAN)
        hr += (work(tip["target"]) or 0) / 30
    return (round(sum(bts) / len(bts), 2) if bts else None), (round(hr) if hr else None)


def ttfc():
    with open(os.path.join(DATA, "ttfc")) as f:
        if time.time() - os.fstat(f.fileno()).st_mtime > 900:   # a stopped tracker must not look live
            return None
        return round(float(f.readline()) / 1000, 1)


def safe(fn):
    try:
        return fn()
    except Exception as e:  # noqa: BLE001
        print(f"{fn.__name__}: {e}", file=sys.stderr)
        return None


def main():
    try:
        with open(OUT) as f:
            h = json.load(f)
    except (OSError, ValueError):
        h = {}
    h = {k: list(h.get(k) or []) for k in ("t",) + KEYS}
    n = len(h["t"])
    for k in KEYS:                      # repair columns of a different length
        h[k] = (h[k] + [None] * n)[:n]
    stats = safe(chain_stats) or (None, None)
    point = {"t": int(time.time()), "tps": safe(tps), "bt": stats[0], "hr": stats[1], "ttfc": safe(ttfc)}
    for k in ("t",) + KEYS:
        h[k] = (h[k] + [point[k]])[-KEEP:]
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(OUT) or ".", prefix=".history.")
    with os.fdopen(fd, "w") as f:
        json.dump(h, f, separators=(",", ":"))
    os.chmod(tmp, 0o644)
    os.replace(tmp, OUT)
    print("point", json.dumps(point))
    return 0


if __name__ == "__main__":
    sys.exit(main())
