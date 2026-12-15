#!/usr/bin/env python3
"""Snapshot performance of every posted video into log/metrics.csv (one row per post per run).

YouTube: views, likes, comments (1 quota unit per 50 videos). Retention for Shorts is only
in YouTube Studio, so it is not here.
Instagram: views, reach, likes, comments, shares, saved, average watch time, skip rate (% who swipe away at the start).
"""
import csv, json, os, subprocess, datetime, pathlib

ROOT = pathlib.Path(os.environ.get("CHANNEL_DIR") or pathlib.Path(__file__).resolve().parent.parent).resolve()   # channel-engine: the channel's private repo checkout
LOG = ROOT / "log" / "uploads.jsonl"
OUT = ROOT / "log" / "metrics.csv"
COMPOSIO = os.environ.get("COMPOSIO_BIN", os.path.expanduser("~/.composio/composio"))
IG_METRICS = ["views", "reach", "likes", "comments", "shares", "saved", "ig_reels_avg_watch_time", "reels_skip_rate"]
IG_EXTRA = ["follows", "profile_visits"]   # 30 Nov (Rishi: test follow / markaible.com asks); asked together, dropped if Instagram refuses them for reels
FIELDS = ["snapshot", "id", "platform", "post_id", "posted_at", "hours_live", "views", "reach", "likes",
          "comments", "shares", "saved", "avg_watch_s", "skip_rate", "follows", "profile_visits"]


# This channel's Composio accounts. Rishi's education channel (rattna-mana-hai) is connected in the same
# Composio account, so every call must name its account or Composio refuses (verified 22 Nov:
# channel-specific values live in channel.json at the repo root (names of Composio connected accounts, never keys)
import json as _json, pathlib as _pathlib
_CH = _json.loads((ROOT / "channel.json").read_text())
ACCOUNTS = {"instagram": _CH["composio"]["instagram"], "youtube": _CH["composio"]["youtube"]}


def proxy(url, toolkit):
    env = {**os.environ, "CI": "false", "COMPOSIO_DISABLE_PERMISSION_UI": "true"}   # CI=true makes the CLI redact ids
    out = subprocess.run([COMPOSIO, "proxy", "-t", toolkit, "--account", ACCOUNTS[toolkit], url], capture_output=True, text=True, timeout=120, env=env)
    try:
        return json.loads(out.stdout)
    except json.JSONDecodeError:
        return {"error": (out.stdout + out.stderr)[-300:]}


def posts():
    seen = {}
    for line in LOG.read_text().splitlines():
        e = json.loads(line)
        if e.get("ok") and e.get("post_id") and "REDACTED" not in str(e["post_id"]):
            seen[(e["platform"], e["post_id"])] = e
    return list(seen.values())


def main():
    # Composio budget (27 Nov): at most one snapshot every 150 min, whichever workflow calls this.
    import os
    stamp = ROOT / "log" / "metrics_at.txt"
    if not os.environ.get("FORCE_METRICS") and stamp.exists():
        try:
            last = datetime.datetime.fromisoformat(stamp.read_text().strip())
            if (datetime.datetime.now(datetime.timezone.utc) - last).total_seconds() < 150 * 60:
                print("metrics: last snapshot under 150 min ago, skipped"); return
        except Exception:
            pass
    now = datetime.datetime.now(datetime.timezone.utc)
    rows = []
    ps = posts()
    yt = [p for p in ps if p["platform"] == "youtube"]
    for i in range(0, len(yt), 50):
        chunk = yt[i:i + 50]
        r = proxy("https://www.googleapis.com/youtube/v3/videos?part=statistics&id=" + ",".join(p["post_id"] for p in chunk), "youtube")
        stats = {it["id"]: it["statistics"] for it in r.get("items", [])}
        if "error" in r:
            print("youtube error:", str(r["error"])[:200])
        for p in chunk:
            s = stats.get(p["post_id"])
            if s:
                rows.append(dict(id=p["id"], platform="youtube", post_id=p["post_id"], posted_at=p["at"],
                                 views=s.get("viewCount"), likes=s.get("likeCount"), comments=s.get("commentCount")))
    # only posts from the last 96 h are re-read (older rows stay in the CSV); re-reading every post ever made
    # grew the Composio call count with each video
    def recent(p):
        try: return (now - datetime.datetime.fromisoformat(p["at"])).total_seconds() < 48 * 3600   # Composio budget: only posts under 2 days old (27 Nov)
        except Exception: return True
    for p in [p for p in ps if p["platform"] == "instagram" and recent(p)]:
        extra = IG_EXTRA if _CH.get("ig_extra_metrics", True) else []   # channel option: Instagram refuses these for reels (philosophy, 30 Nov), which doubles the calls
        r = proxy(f"https://graph.instagram.com/{p['post_id']}/insights?metric={','.join(IG_METRICS + extra)}", "instagram")
        if "data" not in r and extra:
            print("instagram: follows/profile_visits refused, retrying without:", p["id"], str(r)[:160])
            r = proxy(f"https://graph.instagram.com/{p['post_id']}/insights?metric={','.join(IG_METRICS)}", "instagram")
        if "data" not in r:
            print("instagram error:", p["id"], str(r)[:200]); continue
        v = {d["name"]: (d.get("values") or [{}])[0].get("value") for d in r["data"]}
        rows.append(dict(id=p["id"], platform="instagram", post_id=p["post_id"], posted_at=p["at"],
                         views=v.get("views"), reach=v.get("reach"), likes=v.get("likes"), comments=v.get("comments"),
                         shares=v.get("shares"), saved=v.get("saved"),
                         avg_watch_s=round(v["ig_reels_avg_watch_time"] / 1000, 1) if v.get("ig_reels_avg_watch_time") else None,
                         skip_rate=v.get("reels_skip_rate"), follows=v.get("follows"), profile_visits=v.get("profile_visits")))
    new = not OUT.exists()
    if not new:   # a CSV started before follows/profile_visits existed: widen its header once so the columns stay aligned
        with open(OUT, newline="") as f:
            old = list(csv.DictReader(f))
            head = (old and list(old[0].keys())) or []
        if head and head != FIELDS and set(head) <= set(FIELDS):
            with open(OUT, "w", newline="") as f:
                w = csv.DictWriter(f, fieldnames=FIELDS); w.writeheader(); w.writerows(old)
    with open(OUT, "a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        if new:
            w.writeheader()
        for r in rows:
            try:
                posted = datetime.datetime.fromisoformat(r["posted_at"])
                if posted.tzinfo is None:
                    posted = posted.replace(tzinfo=datetime.timezone(datetime.timedelta(hours=5, minutes=30)))
                r["hours_live"] = round((now - posted).total_seconds() / 3600, 1)
            except Exception:
                pass
            w.writerow({"snapshot": now.isoformat(timespec="minutes"), **r})
    print(f"{len(rows)} rows written")
    # channel option "followers_log": true (from philosophy, 28 Nov): one extra call per read run, so follows can be tied to what was posted
    if _CH.get("followers_log"):
        try:
            a = proxy("https://graph.instagram.com/me?fields=followers_count,media_count", "instagram")
            # YouTube subscribers in the same row (Rishi's channel report, 15 Dec: "add the count to the follower log");
            # channels?mine=true costs 1 quota unit; left empty when YouTube refuses (quota) or hides the count
            ys = ""
            try:
                y = proxy("https://www.googleapis.com/youtube/v3/channels?part=statistics&mine=true", "youtube")
                st = (y.get("items") or [{}])[0].get("statistics", {})
                ys = "" if st.get("hiddenSubscriberCount") else st.get("subscriberCount", "")
            except Exception as e:
                print("youtube subscribers skipped:", str(e)[:120])
            fp = ROOT / "log" / "followers.csv"
            new = not fp.exists()
            HEAD = "snapshot,followers,media,youtube_subscribers"
            if not new:
                lines = fp.read_text().split("\n")
                if lines and lines[0].strip() == "snapshot,followers,media":
                    lines[0] = HEAD; fp.write_text("\n".join(lines))
            with open(fp, "a") as f:
                if new: f.write(HEAD + "\n")
                f.write(f"{now.isoformat(timespec='minutes')},{a.get('followers_count', '')},{a.get('media_count', '')},{ys}\n")
        except Exception as e:
            print("followers read skipped:", str(e)[:120])
        # daily new followers from Instagram's account insights (last 30 days; at most one call a day) -> log/followers_daily.csv
        try:
            fd = ROOT / "log" / "followers_daily.csv"
            have = fd.read_text().strip().splitlines()[-1].split(",")[0] if fd.exists() else ""
            if not have[:1].isdigit(): have = ""   # header-only file ("day" sorts after any date, so it never filled)
            yday = (now - datetime.timedelta(days=1)).date().isoformat()
            if have < yday:
                since = int((now - datetime.timedelta(days=29)).timestamp()); until = int(now.timestamp())
                ins = proxy(f"https://graph.instagram.com/me/insights?metric=follower_count&period=day&since={since}&until={until}", "instagram")
                vals = {}
                for m in ins.get("data", []):
                    for v in m.get("values", []):
                        vals[v["end_time"][:10]] = v.get("value", "")
                old_rows, pv = {}, {}
                if fd.exists():
                    for line in fd.read_text().strip().splitlines()[1:]:
                        c = line.split(","); old_rows[c[0]] = c[1] if len(c) > 1 else ""
                        if len(c) > 2: pv[c[0]] = c[2]
                old_rows.update({d: str(n) for d, n in vals.items()})
                # profile visits for yesterday (Rishi's channel report, 15 Dec: a number for people who came to look at the account);
                # Instagram refuses profile_visits per reel, so this is the account total; one call a day, empty if refused
                try:
                    d0 = datetime.datetime.combine(now.date() - datetime.timedelta(days=1), datetime.time(), datetime.timezone.utc)
                    q = proxy(f"https://graph.instagram.com/me/insights?metric=profile_views&period=day&metric_type=total_value"
                              f"&since={int(d0.timestamp())}&until={int(d0.timestamp()) + 86400}", "instagram")
                    tv = (q.get("data") or [{}])[0].get("total_value", {}).get("value")
                    if tv is not None: pv[yday] = str(tv)
                    else: print("profile_views:", str(q)[:160])
                except Exception as e:
                    print("profile_views skipped:", str(e)[:120])
                with open(fd, "w") as f:
                    f.write("day,new_followers,profile_views\n")
                    for d in sorted(set(old_rows) | set(pv)): f.write(f"{d},{old_rows.get(d, '')},{pv.get(d, '')}\n")
                print("followers_daily:", len(vals), "days" if vals else str(ins)[:160])
        except Exception as e:
            print("followers_daily skipped:", str(e)[:120])
    (ROOT / "log" / "metrics_at.txt").write_text(datetime.datetime.now(datetime.timezone.utc).isoformat())


if __name__ == "__main__":
    main()
