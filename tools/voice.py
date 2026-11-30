#!/usr/bin/env python3
"""Turn voice/<id>/lines.json into speech with Deepgram (runs in GitHub Actions; the key is the DEEPGRAM_API_KEY secret).

lines.json: {"model": "aura-2-jupiter-en", "lines": [{"name": "01_hook", "text": "..."}, ...]}
Writes voice/<id>/<name>.mp3 for each line and voice/<id>/status.json. Never prints the key.
Usage: python3 tools/voice.py voice/<id>
"""
import json, os, sys, urllib.request, urllib.error, urllib.parse, datetime

def main(folder):
    key = os.environ.get("DEEPGRAM_API_KEY", "")
    spec = json.load(open(os.path.join(folder, "lines.json")))
    model = spec.get("model", "aura-2-jupiter-en")
    status = {"at": datetime.datetime.utcnow().strftime("%Y-%m-%dT%H:%MZ"), "model": model, "lines": []}
    if not key:
        status["error"] = "DEEPGRAM_API_KEY secret is empty or missing"
    else:
        # mode "whole" (Rishi 28 Nov: "need natural prosody"): voice the whole script in ONE request so sentences flow
        # into each other like real speech; engine/voicetrack.py cuts it back into lines at the natural pauses.
        jobs = [{"name": "whole", "text": " ".join(l["text"] for l in spec["lines"])}] if spec.get("mode") == "whole" else spec["lines"]
        for ln in jobs:
            name, text = ln["name"], ln["text"]
            out = os.path.join(folder, name + ".mp3")
            m = ln.get("model", model)
            ver = "v2" if m.startswith("flux-") else "v1"   # Flux (Hindi voices, e.g. flux-rahul-hi) is on v2
            req = urllib.request.Request(
                "https://api.deepgram.com/" + ver + "/speak?" + urllib.parse.urlencode({"model": m}),
                data=json.dumps({"text": text}).encode(), method="POST",
                headers={"Authorization": "Token " + key, "Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=60) as r:
                    audio = r.read()
                open(out, "wb").write(audio)
                status["lines"].append({"name": name, "ok": True, "bytes": len(audio)})
            except urllib.error.HTTPError as e:
                status["lines"].append({"name": name, "ok": False, "http": e.code, "message": e.read().decode("utf-8", "replace")[:200]})
            except Exception as e:
                status["lines"].append({"name": name, "ok": False, "message": str(e)[:200]})
    # Diction check: transcribe every line back. For Hindi (flux-*) use nova-3 and nova-2 with language=hi:
    # a word the voice SPELLED OUT shows up as loose letters ("m i n u s", "fn"). The agent must read
    # check.json and re-voice any line with letter fragments or a missing first word.
    if key and not status.get("error"):
        hindi = model.startswith("flux-")
        models = [("hi3", "model=nova-3&language=hi"), ("hi2", "model=nova-2&language=hi")] if hindi else [("en3", "model=nova-3&language=en")]
        check = {}
        for ln in jobs:
            f = os.path.join(folder, ln["name"] + ".mp3")
            if not os.path.exists(f): continue
            check[ln["name"]] = {"text": ln["text"]}
            for tag, q in models:
                try:
                    rq = urllib.request.Request("https://api.deepgram.com/v1/listen?" + q + "&smart_format=false", data=open(f, "rb").read(),
                        headers={"Authorization": "Token " + key, "Content-Type": "audio/mpeg"}, method="POST")
                    r = json.load(urllib.request.urlopen(rq, timeout=90))
                    check[ln["name"]][tag] = r["results"]["channels"][0]["alternatives"][0]["transcript"]
                    check[ln["name"]]["dur"] = r["metadata"]["duration"]
                except Exception as e:
                    check[ln["name"]][tag] = "ERR " + str(e)[:80]
        json.dump(check, open(os.path.join(folder, "check.json"), "w"), ensure_ascii=False, indent=1)
    json.dump(status, open(os.path.join(folder, "status.json"), "w"), indent=1)
    print(json.dumps(status))
    return 0

if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
