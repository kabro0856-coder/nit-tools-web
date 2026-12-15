import struct
import zlib
import os
import re
import sqlite3
import time
import uuid
from pathlib import Path
import urllib.request
import urllib.parse
from flask import Flask, render_template, request, jsonify, send_file, send_from_directory, after_this_request, Response
import yt_dlp

app = Flask(__name__)
BASE_DIR = Path(__file__).parent
DOWNLOAD_DIR = BASE_DIR / "downloads"
DOWNLOAD_DIR.mkdir(exist_ok=True)
DB_PATH = BASE_DIR / "nit_tools.db"


def init_db():
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS comments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                message TEXT NOT NULL,
                created_at INTEGER NOT NULL
            )"""
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS stats (
                key TEXT PRIMARY KEY,
                val INTEGER NOT NULL
            )"""
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS active_sessions (
                sid TEXT PRIMARY KEY,
                last_seen INTEGER NOT NULL
            )"""
        )
        conn.execute("INSERT OR IGNORE INTO stats (key, val) VALUES ('total_visits', 0)")
        conn.commit()


init_db()



def get_yt_opts(extra: dict = None) -> dict:
    opts = {
        "extractor_args": {
            "youtube": {
                "player_client": ["android_vr", "ios", "tv", "web"]
            }
        }
    }
    cookies_txt = os.environ.get("YOUTUBE_COOKIES", "").strip()
    if cookies_txt:
        cookie_path = "/tmp/yt_cookies.txt"
        with open(cookie_path, "w", encoding="utf-8") as cf:
            cf.write(cookies_txt)
        opts["cookiefile"] = cookie_path
    if extra:
        opts.update(extra)
    return opts

def detect_platform(url: str) -> str:
    u = url.lower()
    if "youtube.com" in u or "youtu.be" in u:
        return "YouTube"
    if "tiktok.com" in u:
        return "TikTok"
    if "facebook.com" in u or "fb.watch" in u or "fb.com" in u:
        return "Facebook"
    return "Web Video"


def format_duration(seconds) -> str:
    if not seconds:
        return "00:00"
    seconds = int(seconds)
    m, s = divmod(seconds, 60)
    h, m = divmod(m, 60)
    return f"{h:02d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


@app.route("/health")
def health():
    return jsonify({"status": "ok"}), 200


@app.route("/api/thumb")
def proxy_thumb():
    url = (request.args.get("url") or "").strip()
    if not url or not url.startswith(("http://", "https://")):
        return "", 400
    try:
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
                "Referer": "https://www.tiktok.com/",
            },
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = resp.read()
            ctype = resp.headers.get("Content-Type", "image/jpeg")
        return Response(data, mimetype=ctype, headers={"Cache-Control": "public, max-age=3600"})
    except Exception:
        return "", 404




def _make_nit_tools_icon_png(size: int = 180) -> bytes:
    """Pure-Python 180x180 dark/red 'N' PNG icon (used if static/logo.png is absent)."""
    rows = []
    cx = cy = size / 2.0
    r_outer = size * 0.44
    r_inner = size * 0.39
    for y in range(size):
        row = bytearray([0])
        for x in range(size):
            dx, dy = x - cx, y - cy
            dist = (dx * dx + dy * dy) ** 0.5
            r, g, b, a = 7, 3, 5, 255
            if r_inner <= dist <= r_outer:
                r, g, b = 255, 30, 56
            elif dist < r_inner:
                nx, ny = x / size, y / size
                in_n = False
                if 0.28 <= ny <= 0.72:
                    if 0.30 <= nx <= 0.38 or 0.62 <= nx <= 0.70:
                        in_n = True
                    elif 0.35 <= nx <= 0.65:
                        diag_y = 0.28 + (nx - 0.34) / 0.32 * 0.44
                        if abs(ny - diag_y) <= 0.055:
                            in_n = True
                if in_n:
                    r, g, b = 255, 255, 255
                else:
                    r, g, b = 18, 6, 10
            row.extend((r, g, b, a))
        rows.append(bytes(row))
    raw = b"".join(rows)

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b"")


@app.route("/apple-touch-icon.png")
@app.route("/apple-touch-icon-precomposed.png")
@app.route("/favicon.png")
@app.route("/favicon.ico")
def serve_site_icon():
    static_dir = Path(__file__).parent / "static"
    for candidate in ("logo.png", "logo.jpg", "logo.jpeg", "logo.webp"):
        if (static_dir / candidate).exists():
            resp = send_from_directory(static_dir, candidate)
            resp.headers["Cache-Control"] = "public, max-age=300"
            return resp
    return Response(_make_nit_tools_icon_png(), mimetype="image/png", headers={"Cache-Control": "public, max-age=300"})


@app.route("/manifest.json")
def web_manifest():
    return jsonify({
        "name": "NIT TOOLS",
        "short_name": "NIT TOOLS",
        "start_url": "/",
        "display": "standalone",
        "background_color": "#070305",
        "theme_color": "#ff1e38",
        "icons": [
            {
                "src": "/apple-touch-icon.png?v=2",
                "sizes": "512x512",
                "type": "image/png",
                "purpose": "any maskable",
            }
        ],
    })


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/stats", methods=["POST"])
def api_stats():
    data = request.get_json(silent=True) or {}
    sid = (data.get("sid") or str(uuid.uuid4()))[:64]
    is_new = bool(data.get("isNew", False))
    now = int(time.time())

    with sqlite3.connect(DB_PATH) as conn:
        if is_new:
            conn.execute("UPDATE stats SET val = val + 1 WHERE key = 'total_visits'")
        conn.execute(
            "INSERT OR REPLACE INTO active_sessions (sid, last_seen) VALUES (?, ?)",
            (sid, now),
        )
        conn.execute("DELETE FROM active_sessions WHERE last_seen < ?", (now - 90,))
        total = conn.execute("SELECT val FROM stats WHERE key = 'total_visits'").fetchone()[0]
        online = conn.execute("SELECT COUNT(*) FROM active_sessions").fetchone()[0]
        conn.commit()

    return jsonify({"total_visits": total, "online_now": max(1, online)})


@app.route("/api/comments", methods=["GET", "POST"])
def api_comments():
    if request.method == "POST":
        data = request.get_json(silent=True) or {}
        name = (data.get("name") or "អ្នកប្រើប្រាស់").strip()[:40] or "អ្នកប្រើប្រាស់"
        message = (data.get("message") or "").strip()[:500]
        if not message:
            return jsonify({"error": "សូមសរសេរមតិរបស់អ្នក!"}), 400
        now = int(time.time())
        with sqlite3.connect(DB_PATH) as conn:
            conn.execute(
                "INSERT INTO comments (name, message, created_at) VALUES (?, ?, ?)",
                (name, message, now),
            )
            conn.commit()
        return jsonify({"ok": True})

    with sqlite3.connect(DB_PATH) as conn:
        rows = conn.execute(
            "SELECT id, name, message, created_at FROM comments ORDER BY id DESC LIMIT 40"
        ).fetchall()
    return jsonify({
        "comments": [
            {"id": r[0], "name": r[1], "message": r[2], "created_at": r[3]}
            for r in rows
        ]
    })


@app.route("/api/analyze", methods=["POST"])
def analyze():
    data = request.get_json(silent=True) or {}
    url = (data.get("url") or "").strip()
    if not url:
        return jsonify({"error": "សូមបញ្ចូលតំណភ្ជាប់វីដេអូ!"}), 400

    ydl_opts = get_yt_opts({
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "noplaylist": True,
    })

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=False)

        formats = info.get("formats") or []
        heights = sorted(
            {int(f["height"]) for f in formats if f.get("height") and f.get("vcodec") != "none"},
            reverse=True,
        )

        standard_res = [2160, 1440, 1080, 720, 480, 360]
        available = [h for h in standard_res if any(vh >= h for vh in heights)]
        if not available:
            available = [720, 480, 360]

        qualities = []
        for h in available:
            label = (
                "4K Ultra HD" if h >= 2160 else
                "2K QHD" if h >= 1440 else
                "Full HD" if h >= 1080 else
                "HD Ready" if h >= 720 else
                "Standard" if h >= 480 else "Data Saver"
            )
            badge = "BEST" if h == available[0] else f"{h}P"
            qualities.append({
                "id": f"{h}p",
                "height": h,
                "label": label,
                "res": f"{h}p",
                "ext": "MP4",
                "badge": badge,
            })

        qualities.append({
            "id": "mp3",
            "height": 0,
            "label": "Audio Only",
            "res": "320 kbps",
            "ext": "MP3",
            "badge": "AUDIO",
        })

        raw_thumb = info.get("thumbnail") or ""
        if not raw_thumb and info.get("thumbnails"):
            for th in reversed(info["thumbnails"]):
                if th.get("url"):
                    raw_thumb = th["url"]
                    break
        proxied_thumb = f"/api/thumb?url={urllib.parse.quote(raw_thumb, safe='')}" if raw_thumb else ""

        return jsonify({
            "platform": detect_platform(url),
            "title": info.get("title") or "Untitled Video",
            "author": info.get("uploader") or info.get("channel") or "Unknown",
            "duration": format_duration(info.get("duration")),
            "thumbnail": proxied_thumb,
            "preview_url": "",
            "qualities": qualities,
        })
    except Exception as e:
        return jsonify({"error": f"មិនអាចវិភាគវីដេអូបានទេ: {str(e)}"}), 500


@app.route("/api/download", methods=["GET"])
def download():
    url = (request.args.get("url") or "").strip()
    quality = (request.args.get("quality") or "1080p").strip()
    inline_mode = request.args.get("inline") == "1"
    if not url:
        return jsonify({"error": "Missing URL"}), 400

    job_id = uuid.uuid4().hex[:8]
    out_tmpl = str(DOWNLOAD_DIR / f"NIT_TOOLS_{job_id}_%(title).50s.%(ext)s")

    if quality == "mp3":
        ydl_opts = get_yt_opts({
            "format": "bestaudio/best",
            "outtmpl": out_tmpl,
            "noplaylist": True,
            "postprocessors": [{
                "key": "FFmpegExtractAudio",
                "preferredcodec": "mp3",
                "preferredquality": "320",
            }],
        })
    elif inline_mode:
        ydl_opts = get_yt_opts({
            "format": "best[ext=mp4][vcodec^=avc1][height<=720]/bestvideo[vcodec^=avc1][height<=720]+bestaudio/best[ext=mp4][height<=720]/best[height<=720]/best",
            "merge_output_format": "mp4",
            "outtmpl": out_tmpl,
            "noplaylist": True,
        })
    else:
        height = re.sub(r"\D", "", quality) or "1080"
        ydl_opts = get_yt_opts({
            "format": f"bestvideo[height<={height}]+bestaudio/best[height<={height}]/best",
            "merge_output_format": "mp4",
            "outtmpl": out_tmpl,
            "noplaylist": True,
        })

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=True)
            filename = ydl.prepare_filename(info)
            if quality == "mp3":
                filename = str(Path(filename).with_suffix(".mp3"))
            elif not os.path.exists(filename):
                filename = str(Path(filename).with_suffix(".mp4"))

        @after_this_request
        def cleanup(response):
            try:
                if os.path.exists(filename):
                    os.remove(filename)
            except OSError:
                pass
            return response

        return send_file(filename, as_attachment=not inline_mode, conditional=True)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=False)
