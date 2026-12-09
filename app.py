"""
Nox Player YouTube API - Flask sürümü (Termux için, derleme gerektirmez).
Çalıştır:  API_KEY=sifren python app.py
Uç noktalar main.py ile aynı: GET /, GET /status, GET /search, POST /, GET /dl
"""
import base64
import hashlib
import hmac
import json
import os
import re
import shutil
import tempfile
import threading
import time

import yt_dlp
from flask import Flask, Response, jsonify, request, send_file
from werkzeug.middleware.proxy_fix import ProxyFix

API_KEY = os.environ.get("API_KEY", "")
SECRET = (os.environ.get("SECRET") or API_KEY or "change-me").encode()
BASE_URL = os.environ.get("BASE_URL", "").rstrip("/")
MAX_SECONDS = int(os.environ.get("MAX_SECONDS", "3600"))
COOKIES_SRC = os.environ.get("COOKIES_FILE", "/etc/secrets/cookies.txt")

YT_RE = re.compile(r"^https?://([\w-]+\.)?(youtube\.com|youtu\.be|youtube-nocookie\.com)/", re.I)
QUALITIES = {"144", "240", "360", "480", "720", "1080", "1440", "2160"}
slot = threading.Semaphore(2)

app = Flask(__name__)
app.wsgi_app = ProxyFix(app.wsgi_app, x_proto=1, x_host=1)


@app.after_request
def cors(resp):
    resp.headers["Access-Control-Allow-Origin"] = "*"
    resp.headers["Access-Control-Allow-Headers"] = "*"
    resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    return resp


@app.route("/", methods=["OPTIONS"])
@app.route("/search", methods=["OPTIONS"])
@app.route("/dl", methods=["OPTIONS"])
def preflight():
    return Response(status=204)


def err(code, http=200):
    return jsonify({"status": "error", "error": {"code": code}}), http


def sign(payload):
    raw = base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode()).decode()
    return raw + "." + hmac.new(SECRET, raw.encode(), hashlib.sha256).hexdigest()[:32]


def verify(token):
    try:
        raw, sig = token.rsplit(".", 1)
        good = hmac.new(SECRET, raw.encode(), hashlib.sha256).hexdigest()[:32]
        if not hmac.compare_digest(sig, good):
            return None
        data = json.loads(base64.urlsafe_b64decode(raw.encode()))
        return data if data.get("exp", 0) > time.time() else None
    except Exception:
        return None


def authorized():
    if not API_KEY:
        return True
    h = request.headers.get("Authorization", "")
    key = h[8:] if h.lower().startswith("api-key ") else ""
    return hmac.compare_digest(key, API_KEY)


def safe_name(title):
    s = re.sub(r'[\\/:*?"<>|\r\n]+', " ", title or "video").strip()
    return s[:80] or "video"


def base_opts():
    o = {"quiet": True, "no_warnings": True, "noplaylist": True}
    if os.path.exists(COOKIES_SRC):
        dst = "/tmp/yt_cookies.txt"
        if not os.path.exists(dst):
            shutil.copy(COOKIES_SRC, dst)
        o["cookiefile"] = dst
    return o


@app.get("/")
def health():
    return jsonify(ok=True, service="nox-yt-api")


@app.get("/status")
def status():
    return jsonify(
        cookies_found=os.path.exists(COOKIES_SRC),
        yt_dlp=yt_dlp.version.__version__,
        server="flask",
    )


@app.get("/search")
def search():
    if not authorized():
        return jsonify(items=[], error="auth"), 401
    q = request.args.get("q", "").strip()
    n = min(max(int(request.args.get("n", 15) or 15), 1), 25)
    if not q:
        return jsonify(items=[])
    try:
        o = base_opts()
        o["extract_flat"] = True
        with yt_dlp.YoutubeDL(o) as ydl:
            info = ydl.extract_info(f"ytsearch{n}:{q}", download=False)
        items = [
            {"id": e.get("id"), "t": e.get("title"), "c": e.get("channel") or e.get("uploader"), "d": e.get("duration")}
            for e in (info.get("entries") or [])
            if e and e.get("id")
        ]
        return jsonify(items=items)
    except Exception as e:
        print("SEARCH ERROR:", e, flush=True)
        return jsonify(items=[], error=str(e)[:200]), 502


@app.post("/")
def create():
    if not authorized():
        return err("error.api.auth.key.missing", 401)
    body = request.get_json(silent=True) or {}
    url = str(body.get("url", "")).strip()
    if not YT_RE.match(url):
        return err("error.api.link.unsupported")
    q = str(body.get("videoQuality", "720"))
    q = q if q in QUALITIES else "720"
    mode = "audio" if body.get("downloadMode") == "audio" else "video"
    try:
        with yt_dlp.YoutubeDL(base_opts()) as ydl:
            info = ydl.extract_info(url, download=False)
    except Exception as e:
        print("YT ERROR:", e, flush=True)
        msg = str(e).lower()
        if "sign in" in msg or "bot" in msg:
            return err("error.api.youtube.login")
        if "private" in msg:
            return err("error.api.content.video.private")
        if "age" in msg:
            return err("error.api.content.video.age")
        return err("error.api.content.video.unavailable")
    if (info.get("duration") or 0) > MAX_SECONDS:
        return err("error.api.content.too_long")
    token = sign({"u": url, "q": q, "m": mode, "exp": int(time.time()) + 600})
    base = BASE_URL or request.host_url.rstrip("/")
    ext = "mp3" if mode == "audio" else "mp4"
    return jsonify(status="tunnel", url=f"{base}/dl?t={token}", filename=f"{safe_name(info.get('title'))}.{ext}")


@app.get("/dl")
def download():
    d = verify(request.args.get("t", ""))
    if not d:
        return err("error.api.auth.jwt.missing", 403)
    if not slot.acquire(timeout=60):
        return err("error.api.rate_exceeded", 429)
    tmp = tempfile.mkdtemp(prefix="yt_")
    try:
        opts = base_opts()
        opts["outtmpl"] = os.path.join(tmp, "out.%(ext)s")
        if d["m"] == "audio":
            opts["format"] = "bestaudio/best"
            opts["postprocessors"] = [{"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": "192"}]
            media, ext = "audio/mpeg", "mp3"
        else:
            h = d["q"]
            opts["format"] = f"bestvideo[height<={h}]+bestaudio/best[height<={h}]/best"
            opts["merge_output_format"] = "mp4"
            media, ext = "video/mp4", "mp4"
        with yt_dlp.YoutubeDL(opts) as ydl:
            ydl.download([d["u"]])
        files = os.listdir(tmp)
        if not files:
            raise RuntimeError("empty")
        resp = send_file(os.path.join(tmp, files[0]), mimetype=media, as_attachment=True, download_name=f"video.{ext}")
        resp.call_on_close(lambda: shutil.rmtree(tmp, ignore_errors=True))
        return resp
    except Exception as e:
        print("DL ERROR:", e, flush=True)
        shutil.rmtree(tmp, ignore_errors=True)
        return err("error.api.fetch.fail", 502)
    finally:
        slot.release()


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "8000")), threaded=True)
