#!/usr/bin/env python3
"""Publish one video to YouTube (Shorts) and Instagram (Reels) through the Composio CLI.

Runs inside GitHub Actions (see .github/workflows/publish.yml).

    python3 tools/publish.py --all       post every videos/<id>/ not yet posted on both platforms
    python3 tools/publish.py videos/<id> post one folder
    python3 tools/publish.py --check     verify credentials, post nothing

A video is delivered by committing videos/<id>/video.mp4 and videos/<id>/meta.json.
Once it is posted on both platforms, video.mp4 is deleted (the workflow commits that).
A platform that fails 3 times for the same id is skipped from then on.

meta.json fields: id, title, description, tags, categoryId, caption, thumb_offset_ms (optional),
youtube (optional): "now" (default, post to both), "hold" (Instagram only for now; tools/promote.py
later sets "go" for the best performers), "go" (post to YouTube now), "skip" (never post to YouTube).

Every outcome is appended to log/uploads.jsonl. A platform that already has a
successful entry for the same id is never posted again. If the file PAUSE exists
at the repo root, nothing is posted.
"""
import json, os, re, subprocess, sys, time, datetime, pathlib

ROOT = pathlib.Path(os.environ.get("CHANNEL_DIR") or pathlib.Path(__file__).resolve().parent.parent).resolve()   # channel-engine: the channel's private repo checkout
LOG = ROOT / "log" / "uploads.jsonl"
COMPOSIO = os.environ.get("COMPOSIO_BIN", os.path.expanduser("~/.composio/composio"))
BUCKET = os.environ["S3_BUCKET"]
REGION = os.environ.get("S3_REGION", "ap-south-1")


# The Composio CLI replaces IDs with "<REDACTED>" whenever CI=true (GitHub Actions sets it),
# so its calls run with CI=false; the browser approval prompt stays off explicitly.
CENV = {**os.environ, "CI": "false", "COMPOSIO_DISABLE_PERMISSION_UI": "true"}


def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


def log(entry):
    LOG.parent.mkdir(exist_ok=True)
    entry = {"at": now(), **entry}
    with open(LOG, "a") as f:
        f.write(json.dumps(entry) + "\n")
    print("LOG", json.dumps(entry)[:400])


def done(vid, platform):
    if not LOG.exists():
        return False
    for line in LOG.read_text().splitlines():
        try:
            e = json.loads(line)
        except json.JSONDecodeError:
            continue
        if e.get("id") == vid and e.get("platform") == platform and e.get("ok") and e.get("post_id"):
            return True
    return False


# This channel's Composio accounts. Rishi's education channel (rattna-mana-hai) is connected in the same
# Composio account, so every call must name its account or Composio refuses (verified 22 Nov:
# channel-specific values live in channel.json at the repo root (names of Composio connected accounts, never keys)
import json as _json, pathlib as _pathlib
_CH = _json.loads((ROOT / "channel.json").read_text())
ACCOUNTS = {"instagram": _CH["composio"]["instagram"], "youtube": _CH["composio"]["youtube"]}


def run(tool, payload, timeout=900):
    out = subprocess.run([COMPOSIO, "execute", tool, "--account", ACCOUNTS[tool.split("_")[0].lower()], "-d", json.dumps(payload)],
                         capture_output=True, text=True, timeout=timeout, env=CENV)
    try:
        return json.loads(out.stdout)
    except json.JSONDecodeError:
        return {"successful": False, "error": (out.stdout + out.stderr)[-800:]}


def proxy(url, toolkit):
    out = subprocess.run([COMPOSIO, "proxy", "-t", toolkit, "--account", ACCOUNTS[toolkit], url], capture_output=True, text=True, timeout=120, env=CENV)
    try:
        return json.loads(out.stdout)
    except json.JSONDecodeError:
        return {"error": (out.stdout + out.stderr)[-400:]}


# ---------------------------------------------------------------- YouTube
def youtube(folder, meta):
    vid = meta["id"]
    if done(vid, "youtube"):
        print("youtube: already posted"); return True
    payload = {"title": meta["title"][:100], "description": meta.get("description", ""),
               "tags": meta.get("tags", []), "categoryId": str(meta.get("categoryId", "27")),
               "privacyStatus": meta.get("privacyStatus", "public"),
               "videoFile": str((folder / "video.mp4").resolve())}
    r = run("YOUTUBE_MULTIPART_UPLOAD_VIDEO", payload)
    video = ((r.get("data") or {}).get("video") or {})
    if r.get("successful") and video.get("id") and "REDACTED" not in video["id"]:
        log({"id": vid, "platform": "youtube", "ok": True, "post_id": video["id"],
             "url": f"https://youtu.be/{video['id']}"})
        set_language(video["id"], meta, meta.get("language", _CH.get("language", "hi")))  # Hinglish channel; English tests set "language": "en"
        return True
    err = json.dumps(r.get("error") or r.get("data"))[:600]
    if "quota" in err.lower():
        log({"id": vid, "platform": "youtube", "ok": False, "queued": True, "error": "quota exceeded, will retry"})
    else:
        log({"id": vid, "platform": "youtube", "ok": False, "error": err})
    return False


def set_language(video_id, meta, lang="en"):
    """The upload tool has no language field and YouTube guessed Hindi for some videos.
    videos.update replaces the whole snippet, so the full snippet is sent again."""
    body = {"id": video_id, "snippet": {
        "title": meta["title"][:100], "description": meta.get("description", ""),
        "tags": meta.get("tags", []), "categoryId": str(meta.get("categoryId", "27")),
        "defaultLanguage": lang, "defaultAudioLanguage": meta.get("audio_language", lang)}}
    out = subprocess.run([COMPOSIO, "proxy", "-t", "youtube", "--account", ACCOUNTS["youtube"], "-X", "PUT", "-H", "content-type: application/json",
                          "-d", json.dumps(body), "https://www.googleapis.com/youtube/v3/videos?part=snippet"],
                         capture_output=True, text=True, timeout=120, env=CENV)
    ok = '"defaultAudioLanguage"' in out.stdout
    print("youtube language:", "set to " + lang if ok else "not set " + (out.stdout + out.stderr)[-300:])


# ---------------------------------------------------------------- Instagram
def s3_client():
    import boto3
    from botocore.config import Config
    return boto3.client("s3", region_name=REGION, endpoint_url=f"https://s3.{REGION}.amazonaws.com",
                        config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"}))


def instagram(folder, meta):
    vid = meta["id"]
    if done(vid, "instagram"):
        print("instagram: already posted"); return True
    me = run("INSTAGRAM_GET_USER_INFO", {}).get("data") or {}
    if not me.get("id"):
        log({"id": vid, "platform": "instagram", "ok": False, "error": "could not read the Instagram account"}); return False
    s3 = s3_client()
    key = f"{int(time.time())}-{vid}.mp4"
    s3.upload_file(str(folder / "video.mp4"), BUCKET, key, ExtraArgs={"ContentType": "video/mp4"})
    url = s3.generate_presigned_url("get_object", Params={"Bucket": BUCKET, "Key": key}, ExpiresIn=3600)
    # DUPLICATE GUARD (from philosophy channel, 28 Nov): if one of the last 5 Instagram posts already has this exact
    # caption, record it and do not post again (a run that posted but could not push its log line re-posts otherwise).
    try:
        recent = proxy("https://graph.instagram.com/me/media?fields=id,caption,permalink&limit=5", "instagram").get("data", [])
        cap = (meta.get("caption", "") or "").strip()
        for m in recent:
            if cap and (m.get("caption") or "").strip() == cap:
                log({"id": meta["id"], "platform": "instagram", "ok": True, "post_id": m["id"], "url": m.get("permalink"), "note": "already on Instagram (duplicate guard); not posted again"})
                return True
    except Exception as e:
        print("duplicate guard skipped:", str(e)[:120])
    payload = {"media_type": "REELS", "video_url": url, "caption": meta.get("caption", ""), "share_to_feed": True}
    if meta.get("thumb_offset_ms") is not None:
        payload["thumb_offset"] = int(meta["thumb_offset_ms"])
    c = run("INSTAGRAM_CREATE_MEDIA_CONTAINER", payload)
    cid = (c.get("data") or {}).get("id")
    if not cid:
        log({"id": vid, "platform": "instagram", "ok": False, "error": json.dumps(c)[:600]}); return False
    status = ""
    for _ in range(45):
        time.sleep(12)  # fewer status calls (Composio budget, 27 Nov)
        status = json.dumps(run("INSTAGRAM_GET_POST_STATUS", {"creation_id": cid}).get("data"))
        if any(s in status for s in ("FINISHED", "ERROR", "EXPIRED")):
            break
    if "FINISHED" not in status:
        log({"id": vid, "platform": "instagram", "ok": False, "error": "processing: " + status[:300]}); return False
    res = run("INSTAGRAM_CREATE_POST", {"ig_user_id": str(me["id"]), "creation_id": cid})
    pid = (res.get("data") or {}).get("id")
    if not pid:
        log({"id": vid, "platform": "instagram", "ok": False, "error": json.dumps(res)[:600]}); return False
    link = proxy(f"https://graph.instagram.com/{pid}?fields=permalink", "instagram").get("permalink")
    log({"id": vid, "platform": "instagram", "ok": True, "post_id": pid, "url": link})
    return True


def failures(vid, platform):
    if not LOG.exists():
        return 0
    n = 0
    for line in LOG.read_text().splitlines():
        try:
            e = json.loads(line)
        except json.JSONDecodeError:
            continue
        if e.get("id") == vid and e.get("platform") == platform and not e.get("ok") and not e.get("queued"):
            n += 1
    return n


def publish_folder(folder):
    meta = json.loads((folder / "meta.json").read_text())
    vid = meta["id"]
    yt_mode = meta.get("youtube", "now")
    yt_finished = lambda: done(vid, "youtube") or yt_mode == "skip"
    if not (folder / "video.mp4").exists():
        if not (done(vid, "instagram") and yt_finished()):
            print(f"{vid}: video.mp4 missing")
        return True
    ok = True
    targets = [("instagram", instagram)]
    if yt_mode in ("now", "go") and YT_UNVERIFIED:
        print(f"{vid}: YouTube left for a later run (account could not be checked)")
    elif yt_mode in ("now", "go"):
        targets.append(("youtube", youtube))
    elif not done(vid, "youtube"):
        print(f"{vid}: YouTube is '{yt_mode}'")
    for platform, fn in targets:
        if done(vid, platform):
            continue
        if failures(vid, platform) >= 3:
            print(f"{vid}: {platform} failed 3 times, giving up"); ok = False; continue
        try:
            ok = fn(folder, meta) and ok
        except Exception as e:
            log({"id": vid, "platform": platform, "ok": False, "error": f"{type(e).__name__}: {e}"[:600]}); ok = False
    if done(vid, "instagram") and yt_finished():
        (folder / "video.mp4").unlink()          # nothing left to post: keep the repo small
        print(f"{vid}: finished (YouTube {'posted' if done(vid, 'youtube') else 'skipped'}), video file removed")
    return ok


def repair_youtube_ids():
    """Entries logged while CI redaction was on have post_id '<REDACTED>'. Find the real id by title."""
    if not LOG.exists():
        return
    bad = []
    for line in LOG.read_text().splitlines():
        e = json.loads(line)
        if e.get("platform") == "youtube" and e.get("ok") and "REDACTED" in str(e.get("post_id")):
            bad.append(e["id"])
    fixed = {json.loads(l)["id"] for l in LOG.read_text().splitlines()
             if json.loads(l).get("platform") == "youtube" and json.loads(l).get("ok") and "REDACTED" not in str(json.loads(l).get("post_id"))}
    bad = [b for b in dict.fromkeys(bad) if b not in fixed]
    if not bad:
        return
    ch = proxy("https://www.googleapis.com/youtube/v3/channels?part=contentDetails&mine=true", "youtube")
    try:
        uploads = ch["items"][0]["contentDetails"]["relatedPlaylists"]["uploads"]
    except (KeyError, IndexError):
        print("repair: could not read the uploads playlist", str(ch)[:200]); return
    items = proxy(f"https://www.googleapis.com/youtube/v3/playlistItems?part=snippet&maxResults=25&playlistId={uploads}", "youtube").get("items", [])
    for vid in bad:
        meta_path = ROOT / "videos" / vid / "meta.json"
        if not meta_path.exists():
            continue
        title = json.loads(meta_path.read_text())["title"][:100]
        match = [i["snippet"]["resourceId"]["videoId"] for i in items if i["snippet"]["title"] == title]
        if match:
            log({"id": vid, "platform": "youtube", "ok": True, "post_id": match[0], "url": f"https://youtu.be/{match[0]}", "repaired": True})


YT_UNVERIFIED = False


def verify_accounts():
    """channel-engine guard (30 Nov): one engine can reach every channel's accounts, so before posting anything check that
    the connected Instagram and YouTube accounts are the ones this channel's channel.json names. Mismatch: post nothing."""
    want_ig = (_CH.get("instagram_handle") or "").lstrip("@").lower()
    m = re.search(r"UC[\w-]{22}", str(_CH.get("youtube_channel_id") or _CH.get("youtube_channel") or ""))
    want_yt = m.group(0) if m else ""
    ig = run("INSTAGRAM_GET_USER_INFO", {})
    got_ig = str((ig.get("data") or {}).get("username") or "").lower()
    if not want_ig or got_ig != want_ig:
        print("GUARD: Instagram account does not match channel.json; posting nothing"); return False
    if want_yt:
        ch = proxy("https://www.googleapis.com/youtube/v3/channels?part=id&mine=true", "youtube")
        if "items" not in ch:
            # an API error (e.g. the daily quota, 30 Nov) is not a mismatch: Instagram is verified, so post there and leave
            # YouTube for a later run (the 6-hourly retry), instead of blocking every platform.
            global YT_UNVERIFIED
            YT_UNVERIFIED = True
            print("GUARD: YouTube could not be checked (" + str(ch)[:160] + "); YouTube skipped this run, Instagram goes ahead")
            return True
        ids = [i.get("id") for i in ch.get("items", [])]
        if want_yt not in ids:
            print("GUARD: YouTube channel does not match channel.json; posting nothing", ids); return False
    return True


def main():
    if (ROOT / "PAUSE").exists():
        print("PAUSE file present: posting nothing."); return 0
    args = sys.argv[1:]
    if not args:
        sys.exit(__doc__)
    if args[0] == "--check":
        ch = proxy("https://www.googleapis.com/youtube/v3/channels?part=snippet&mine=true", "youtube")
        print("YouTube:", [(i["snippet"]["title"], i["id"]) for i in ch.get("items", [])] or ch)   # the id is what channel.json youtube_channel needs
        ig = run("INSTAGRAM_GET_USER_INFO", {})
        print("Instagram:", (ig.get("data") or {}).get("username") or ig)
        s3 = s3_client(); s3.put_object(Bucket=BUCKET, Key="check.txt", Body=b"ok"); print("S3 write ok:", BUCKET)
        return 0
    if not verify_accounts():
        return 2
    if args[0] == "--all":
        repair_youtube_ids()
        ok = True
        for meta in sorted((ROOT / "videos").glob("*/meta.json")):
            ok = publish_folder(meta.parent) and ok
        return 0 if ok else 1
    return 0 if publish_folder(pathlib.Path(args[0]).resolve()) else 1


if __name__ == "__main__":
    sys.exit(main())
