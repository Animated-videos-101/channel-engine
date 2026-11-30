#!/usr/bin/env python3
"""Find unreplied comments on our Instagram reels and YouTube Shorts, and post replies (Rishi, 23 Nov:
"on each run see the comments and reply to the unreplied ones").

Runs where the Composio CLI is logged in (Rishi's Mac, or the Actions runner):

    python3 tools/comments.py list                       unreplied comments as JSON lines (also log/comments_pending.json)
    python3 tools/comments.py reply ig <comment_id> "text"
    python3 tools/comments.py reply yt <comment_id> "text"
    python3 tools/comments.py comment ig <media_id> "text"   the channel's own first comment under a video (channel option first_comment; from philosophy, 30 Nov)

Replies are appended to log/comments.jsonl. A comment counts as replied when we (the channel) already
answered it, or when it is our own comment.
"""
import json, os, pathlib, subprocess, sys, datetime as dt

ROOT = pathlib.Path(os.environ.get("CHANNEL_DIR") or pathlib.Path(__file__).resolve().parent.parent).resolve()   # channel-engine: the channel's private repo checkout
UPLOADS = ROOT / "log" / "uploads.jsonl"
LOG = ROOT / "log" / "comments.jsonl"
PENDING = ROOT / "log" / "comments_pending.json"
COMPOSIO = os.environ.get("COMPOSIO_BIN", os.path.expanduser("~/.composio/composio"))
CENV = {**os.environ, "CI": "false", "COMPOSIO_DISABLE_PERMISSION_UI": "true"}
# channel-specific values live in channel.json at the repo root (names of Composio connected accounts, never keys)
import json as _json, pathlib as _pathlib
_CH = _json.loads((ROOT / "channel.json").read_text())
ACCOUNTS = {"instagram": _CH["composio"]["instagram"], "youtube": _CH["composio"]["youtube"]}
IG_USER = (_CH.get("instagram_handle") or "").lstrip("@")   # channel-engine: from channel.json (was hardcoded to the philosophy handle)
GRAPH = "https://graph.instagram.com/v23.0"
YT = "https://www.googleapis.com/youtube/v3"


def proxy(toolkit, url, method="GET", body=None):
    cmd = [COMPOSIO, "proxy", "-t", toolkit, "--account", ACCOUNTS[toolkit], url]
    if method != "GET": cmd += ["-X", method]
    if body is not None: cmd += ["-H", "content-type: application/json", "-d", json.dumps(body)]
    out = subprocess.run(cmd, capture_output=True, text=True, timeout=120, env=CENV)
    t = out.stdout; i = t.find("{")
    if i < 0: raise RuntimeError((t + out.stderr)[-400:])
    d = json.loads(t[i:])
    d = d.get("data", d) if isinstance(d, dict) and "data" in d and isinstance(d["data"], dict) else d
    if isinstance(d, dict) and d.get("error"): raise RuntimeError(json.dumps(d["error"])[:400])
    return d


def posted(platform):
    seen = {}
    for line in UPLOADS.read_text().splitlines():
        try: e = json.loads(line)
        except json.JSONDecodeError: continue
        if e.get("ok") and e.get("platform") == platform and e.get("post_id") and "REDACTED" not in e["post_id"]:
            seen[e["post_id"]] = e["id"]
    return seen


SEEN = {"ig": 0, "yt": 0}   # all comments read, so "0 unreplied" can be told apart from "0 comments"

# ---- comment counts from the last metrics snapshot gate the reading (28 Nov) ---------------------------------
# Neither platform gives us a usable comment webhook (Instagram's needs our own reviewed Meta app; YouTube has none),
# but the metrics run already fetches each post's comment COUNT. So a post's comments are only listed when its count
# changed since we last looked: no new comments = no Composio calls. Once a day everything is read in full as a net.
import csv
METRICS = ROOT / "log" / "metrics.csv"
STATE = ROOT / "log" / "comments_counts.json"
NOTE = []


def counts():
    """post_id -> comment count, from the newest metrics snapshot of each platform"""
    if not METRICS.exists(): return {}, {}
    rows = list(csv.DictReader(open(METRICS)))
    out = {}
    for plat in ("instagram", "youtube"):
        pr = [r for r in rows if r["platform"] == plat]
        if not pr: out[plat] = {}; continue
        last = pr[-1]["snapshot"]
        out[plat] = {r["post_id"]: int(float(r["comments"] or 0)) for r in pr if r["snapshot"] == last and r.get("post_id")}
    return out["instagram"], out["youtube"]


def load_state():
    try: return json.loads(STATE.read_text())
    except Exception: return {"ig": {}, "yt_total": None, "full_at": ""}


STATE_NOW = load_state()


def live_counts():
    """Comment counts straight from the platforms in TWO calls (one per platform), so this job does not depend on a
    metrics run: Instagram's media list returns comments_count for the last 25 posts, and one YouTube videos call covers
    50 ids. Falls back to the last metrics snapshot per platform if a call fails."""
    ig, yt = counts()
    try:
        d = proxy("instagram", f"{GRAPH}/me/media?fields=id,comments_count&limit=25")
        got = {m["id"]: int(m.get("comments_count") or 0) for m in d.get("data", [])}
        if got: ig = got; NOTE.append(f"instagram counts: 1 call, {len(got)} posts")
    except Exception as e:
        NOTE.append(f"instagram counts from metrics ({str(e)[:60]})")
    try:
        ids = list(posted("youtube"))[-50:]
        d = proxy("youtube", f"{YT}/videos?part=statistics&id=" + ",".join(ids))
        got = {it["id"]: int(it["statistics"].get("commentCount") or 0) for it in d.get("items", [])}
        if got: yt = got; NOTE.append(f"youtube counts: 1 call, {len(got)} videos")
    except Exception as e:
        NOTE.append(f"youtube counts from metrics ({str(e)[:60]})")
    return ig, yt


IGC, YTC = {}, {}
FULL = STATE_NOW.get("full_at", "")[:10] != dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")


# from philosophy (29-30 Nov): our own log is a second check (a renamed handle, or a reply sent before the IG read caught up),
# and viewers who answer the first comment are listed as "<our comment id>/<their reply id>".
def _log_ids(key):
    try: return {json.loads(l).get(key) for l in open(ROOT / "log" / "comments.jsonl") if l.strip()}
    except Exception: return set()
ANSWERED, OURS = _log_ids("comment_id"), _log_ids("reply_id")
FIRSTS = {json.loads(l).get("reply_id") for l in open(ROOT / "log" / "comments.jsonl") if l.strip() and '"first_comment"' in l} if (ROOT / "log" / "comments.jsonl").exists() else set()


def ig_unreplied():
    out = []
    skipped = 0
    for media, vid in list(posted("instagram").items())[-12:]:
        n = IGC.get(media)
        if not FULL and (n is None or n == STATE_NOW["ig"].get(media, 0)):
            skipped += 1; continue                      # count unchanged (or not measured yet): nothing new to read
        try:
            d = proxy("instagram", f"{GRAPH}/{media}/comments?fields=id,text,username,timestamp,replies{{id,username,text}}&limit=50")
        except Exception as e:
            print(f"ig {vid}: {e}", file=sys.stderr); continue
        for c in d.get("data", []):
            SEEN["ig"] += 1
            reps = (c.get("replies") or {}).get("data", [])
            if c.get("username") == IG_USER or c["id"] in OURS:                 # our own comment or reply (the handle can be renamed, so also go by our log)
                if c["id"] in FIRSTS:                                           # our first comment (the question): viewers answer it as replies; each answer is pending until we reply
                    for r in reps:
                        if r.get("username") == IG_USER or r.get("id") in OURS or r.get("id") in ANSWERED: continue
                        out.append({"platform": "ig", "video": vid, "comment_id": f"{c['id']}/{r['id']}", "user": r.get("username"), "text": r.get("text", ""), "at": r.get("timestamp"), "under": "our first comment"})
                continue
            if c["id"] in ANSWERED or any(r.get("username") == IG_USER or r.get("id") in OURS for r in reps): continue
            out.append({"platform": "ig", "video": vid, "comment_id": c["id"], "user": c.get("username"), "text": c.get("text", ""), "at": c.get("timestamp")})
        if n is not None: STATE_NOW["ig"][media] = n
    NOTE.append(f"instagram: {skipped} posts skipped, count unchanged" if not FULL else "instagram: daily full read")
    return out


def yt_unreplied():
    out = []
    total = sum(YTC.values()) if YTC else None
    if not FULL and total is not None and total == STATE_NOW.get("yt_total"):
        NOTE.append("youtube: skipped, count unchanged"); return out
    ch = proxy("youtube", f"{YT}/channels?part=id&mine=true")["items"][0]["id"]
    ids = posted("youtube")
    tok = ""
    for _ in range(5):
        d = proxy("youtube", f"{YT}/commentThreads?part=snippet,replies&allThreadsRelatedToChannelId={ch}&maxResults=100&order=time" + (f"&pageToken={tok}" if tok else ""))
        for th in d.get("items", []):
            top = th["snippet"]["topLevelComment"]; s = top["snippet"]; SEEN["yt"] += 1
            if s.get("authorChannelId", {}).get("value") == ch: continue
            reps = th.get("replies", {}).get("comments", [])
            if any(r["snippet"].get("authorChannelId", {}).get("value") == ch for r in reps): continue
            out.append({"platform": "yt", "video": ids.get(th["snippet"].get("videoId"), th["snippet"].get("videoId")), "comment_id": top["id"],
                        "user": s.get("authorDisplayName"), "text": s.get("textOriginal", ""), "at": s.get("publishedAt")})
        tok = d.get("nextPageToken")
        if not tok: break
    if total is not None: STATE_NOW["yt_total"] = total
    NOTE.append("youtube: read" if not FULL else "youtube: daily full read")
    return out


def first_comment(platform, media, text):
    """Post the video's question as the channel's own first comment (feature `first_comment`, 30 Nov). media = IG media id or YouTube video id."""
    if platform == "ig":
        d = proxy("instagram", f"{GRAPH}/{media}/comments", "POST", {"message": text})
    else:
        d = proxy("youtube", f"{YT}/commentThreads?part=snippet", "POST", {"snippet": {"videoId": media, "topLevelComment": {"snippet": {"textOriginal": text}}}})
    rid = d.get("id")
    with open(LOG, "a") as f:
        f.write(json.dumps({"at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "platform": platform, "kind": "first_comment",
                            "media": media, "reply_id": rid, "text": text}) + "\n")
    print("first comment", platform, media, rid)
    if not rid: sys.exit("no comment id returned")


def reply(platform, cid, text):
    answered = cid
    if "/" in cid: cid, answered = cid.split("/", 1)        # "<our first comment id>/<viewer reply id>": Instagram replies are flat, so answer under our comment and log the viewer's id
    if platform == "ig":
        d = proxy("instagram", f"{GRAPH}/{cid}/replies", "POST", {"message": text})
        rid = d.get("id")
    else:
        d = proxy("youtube", f"{YT}/comments?part=snippet", "POST", {"snippet": {"parentId": cid, "textOriginal": text}})
        rid = d.get("id")
    with open(LOG, "a") as f:
        f.write(json.dumps({"at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "platform": platform,
                            "comment_id": answered, "reply_id": rid, "text": text}) + "\n")
    print("replied", platform, cid, rid)


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "list":
        IGC, YTC = live_counts()
        items = []
        for fn in (ig_unreplied, yt_unreplied):
            try: items += fn()
            except Exception as e: print(f"{fn.__name__}: {e}", file=sys.stderr)
        PENDING.write_text(json.dumps(items, indent=1, ensure_ascii=False) + "\n")
        if FULL: STATE_NOW["full_at"] = dt.datetime.now(dt.timezone.utc).isoformat(timespec="minutes")
        STATE.write_text(json.dumps(STATE_NOW, indent=1) + "\n")
        for it in items: print(json.dumps(it, ensure_ascii=False))
        print(f"{len(items)} unreplied (comment threads read: instagram {SEEN['ig']}, youtube {SEEN['yt']}; {'; '.join(NOTE)})", file=sys.stderr)
    elif len(sys.argv) == 5 and sys.argv[1] == "comment" and sys.argv[2] in ("ig", "yt"):
        first_comment(sys.argv[2], sys.argv[3], sys.argv[4])
    elif len(sys.argv) == 5 and sys.argv[1] == "reply" and sys.argv[2] in ("ig", "yt"):
        reply(sys.argv[2], sys.argv[3], sys.argv[4])
    else:
        sys.exit(__doc__)
