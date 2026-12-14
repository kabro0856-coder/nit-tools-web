import asyncio
import base64
import json
import os
import re
import sqlite3
import subprocess
import time
import uuid
import zipfile
from pathlib import Path
import edge_tts
import requests
import socket
import urllib3.util.connection as urllib3_cn
urllib3_cn.allowed_gai_family = lambda: socket.AF_INET
from flask import Flask, render_template, request, jsonify, send_file, after_this_request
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



_CACHED_MODEL = None

def call_gemini_generate(api_key: str, payload: dict, timeout=(8, 25)):
    global _CACHED_MODEL
    candidates = []
    if _CACHED_MODEL:
        candidates.append(_CACHED_MODEL)
    for m in ("gemini-flash-latest", "gemini-2.5-flash", "gemini-2.5-flash-lite", "gemini-3.8-flash"):
        if m not in candidates:
            candidates.append(m)

    # Also discover available models from API if not cached yet
    if not _CACHED_MODEL:
        try:
            m_resp = requests.get(f"https://generativelanguage.googleapis.com/v1beta/models?key={api_key}", timeout=(6, 10))
            if m_resp.ok:
                for m in m_resp.json().get("models", []):
                    name = (m.get("name") or "").replace("models/", "")
                    methods = m.get("supportedGenerationMethods") or []
                    if "generateContent" in methods and "flash" in name and name not in candidates:
                        candidates.insert(0, name)
        except Exception:
            pass

    last_err = ""
    for model in candidates[:5]:
        try:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
            resp = requests.post(url, json=payload, timeout=timeout)
            if resp.ok:
                _CACHED_MODEL = model
                return resp.json()["candidates"][0]["content"]["parts"][0]["text"], None
            last_err = f"{model} ({resp.status_code}): {resp.text[:220]}"
            if resp.status_code in (401, 403):
                break
        except Exception as e:
            last_err = f"{model}: {str(e)}"
            continue
    return None, last_err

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


@app.route("/")
def index():
    return render_template("index.html")


# ==========================================
# VISITOR STATS & PUBLIC COMMENTS
# ==========================================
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
        name = (data.get("name") or "Anonymous").strip()[:40] or "Anonymous"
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


# ==========================================
# VIDEO ANALYZE, PREVIEW STREAM & DOWNLOAD
# ==========================================
@app.route("/api/analyze", methods=["POST"])
def analyze():
    data = request.get_json(silent=True) or {}
    url = (data.get("url") or "").strip()
    if not url:
        return jsonify({"error": "សូមបញ្ចូលតំណភ្ជាប់វីដេអូ!"}), 400

    ydl_opts = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "noplaylist": True,
    }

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

        # Find a direct playable MP4 URL for instant preview if available
        preview_url = ""
        for f in reversed(formats):
            if f.get("ext") == "mp4" and f.get("vcodec") != "none" and f.get("acodec") != "none" and f.get("url"):
                preview_url = f["url"]
                break

        return jsonify({
            "platform": detect_platform(url),
            "title": info.get("title") or "Untitled Video",
            "author": info.get("uploader") or info.get("channel") or "Unknown",
            "duration": format_duration(info.get("duration")),
            "thumbnail": info.get("thumbnail") or "",
            "preview_url": preview_url,
            "qualities": qualities,
        })
    except Exception as e:
        return jsonify({"error": f"មិនអាចវិភាគវីដេអូបានទេ: {str(e)}"}), 500


@app.route("/api/profile", methods=["POST"])
def analyze_profile():
    data = request.get_json(silent=True) or {}
    url = (data.get("url") or "").strip()
    if not url:
        return jsonify({"error": "សូមបញ្ចូល Link Profile ឬ Playlist!"}), 400

    ydl_opts = {
        "quiet": True,
        "no_warnings": True,
        "extract_flat": "in_playlist",
        "playlistend": 18,
    }
    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=False)

        entries = info.get("entries") or []
        videos = []
        for idx, e in enumerate(entries):
            if not e:
                continue
            v_url = e.get("url") or e.get("webpage_url") or ""
            if v_url and not v_url.startswith("http"):
                if "youtube.com" in url or "youtu.be" in url:
                    v_url = f"https://www.youtube.com/watch?v={v_url}"
            thumb = ""
            if e.get("thumbnails"):
                thumb = e["thumbnails"][-1].get("url", "")
            elif e.get("thumbnail"):
                thumb = e["thumbnail"]
            videos.append({
                "index": idx + 1,
                "title": e.get("title") or f"Video #{idx + 1}",
                "url": v_url,
                "duration": format_duration(e.get("duration")),
                "thumbnail": thumb,
            })

        return jsonify({
            "platform": detect_platform(url),
            "profile_title": info.get("title") or info.get("uploader") or "Profile Videos",
            "videos": videos,
        })
    except Exception as e:
        return jsonify({"error": f"មិនអាចទាញបញ្ជី Profile បានទេ: {str(e)}"}), 500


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
        ydl_opts = {
            "format": "bestaudio/best",
            "outtmpl": out_tmpl,
            "noplaylist": True,
            "postprocessors": [{
                "key": "FFmpegExtractAudio",
                "preferredcodec": "mp3",
                "preferredquality": "320",
            }],
        }
    else:
        height = re.sub(r"\D", "", quality) or "1080"
        ydl_opts = {
            "format": f"bestvideo[height<={height}]+bestaudio/best[height<={height}]/best",
            "merge_output_format": "mp4",
            "outtmpl": out_tmpl,
            "noplaylist": True,
        }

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

        return send_file(filename, as_attachment=not inline_mode)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/download_batch", methods=["POST"])
def download_batch():
    data = request.get_json(silent=True) or {}
    urls = data.get("urls") or []
    quality = (data.get("quality") or "720p").strip()
    if not urls:
        return jsonify({"error": "សូមជ្រើសរើសវីដេអូយ៉ាងតិច ១!"}), 400

    urls = urls[:10]  # Limit batch size to prevent server timeout
    job_id = uuid.uuid4().hex[:8]
    batch_dir = DOWNLOAD_DIR / f"batch_{job_id}"
    batch_dir.mkdir(exist_ok=True)
    zip_path = DOWNLOAD_DIR / f"NIT_TOOLS_Profile_{job_id}.zip"
    height = re.sub(r"\D", "", quality) or "720"

    ydl_opts = {
        "format": f"bestvideo[height<={height}]+bestaudio/best[height<={height}]/best",
        "merge_output_format": "mp4",
        "outtmpl": str(batch_dir / "%(title).50s.%(ext)s"),
        "noplaylist": True,
        "ignoreerrors": True,
    }

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            ydl.download(urls)

        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            for f in batch_dir.iterdir():
                if f.is_file():
                    zf.write(f, arcname=f.name)

        @after_this_request
        def cleanup(response):
            try:
                for f in batch_dir.iterdir():
                    f.unlink(missing_ok=True)
                batch_dir.rmdir()
                zip_path.unlink(missing_ok=True)
            except OSError:
                pass
            return response

        return send_file(zip_path, as_attachment=True)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


# ==========================================
# GENERAL AI CHAT (CODING, WEBSITES, Q&A)
# ==========================================
@app.route("/api/chat", methods=["POST"])
def chat():
    data = request.get_json(silent=True) or {}
    message = (data.get("message") or "").strip()
    history = data.get("history") or []
    lang = data.get("lang", "km")
    if not message:
        return jsonify({"reply": "សូមសរសេរសំណួររបស់អ្នក!" if lang == "km" else "Please enter a message!"}), 400

    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if api_key:
        try:
            sys_prompt = (
                "You are NIT AI, an expert full-stack developer, coding mentor, and general knowledge AI assistant "
                "built into NIT TOOLS. You can write complete, ready-to-run HTML, CSS, JavaScript, Python, and other code, "
                "help build websites, answer any general questions, and assist with video downloading/dubbing. "
                "Always reply in the user's language (Khmer or English) and wrap code in proper markdown ```language blocks."
            )
            contents = []
            for h in history[:-1][-6:]:
                txt = (h.get("text") or "").strip()
                if not txt:
                    continue
                role = "user" if h.get("role") == "user" else "model"
                contents.append({"role": role, "parts": [{"text": txt}]})
            contents.append({"role": "user", "parts": [{"text": message}]})

            payload = {
                "system_instruction": {"parts": [{"text": sys_prompt}]},
                "contents": contents,
            }
            reply, err = call_gemini_generate(api_key, payload, timeout=(8, 30))
            if reply:
                return jsonify({"reply": reply})
            return jsonify({"reply": f"Gemini API Error — {err}"})
        except Exception as e:
            return jsonify({"reply": f"Error calling Gemini API: {str(e)}"})

    return jsonify({
        "reply": "សូមដាក់ `GEMINI_API_KEY` ក្នុង Railway Variables ដើម្បីឱ្យ NIT AI អាចសរសេរកូដ HTML/Python និងឆ្លើយសំណួរទូទៅបានគ្រប់យ៉ាង!"
        if lang == "km"
        else "Please set `GEMINI_API_KEY` in Railway Variables to enable full coding & general AI chat!"
    })


# ==========================================
# CHINESE -> KHMER AI DUBBING STUDIO
# ==========================================
def parse_time_sec(ts: str) -> float:
    parts = ts.strip().split(":")
    if len(parts) == 3:
        return int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
    if len(parts) == 2:
        return int(parts[0]) * 60 + float(parts[1])
    return float(ts)


@app.route("/api/dub/upload_translate", methods=["POST"])
def dub_upload_translate():
    if "video" not in request.files:
        return jsonify({"error": "សូមជ្រើសរើសឯកសារវីដេអូ!"}), 400

    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        return jsonify({"error": "ត្រូវការ GEMINI_API_KEY ក្នុង Railway Variables ដើម្បីបកប្រែរឿងចិនជាខ្មែរ!"}), 400

    file = request.files["video"]
    job_id = uuid.uuid4().hex[:8]
    vid_path = DOWNLOAD_DIR / f"dub_src_{job_id}.mp4"
    aud_path = DOWNLOAD_DIR / f"dub_aud_{job_id}.mp3"
    file.save(vid_path)

    try:
        # Extract compressed audio to send fast to Gemini
        subprocess.run(
            ["ffmpeg", "-y", "-i", str(vid_path), "-vn", "-ac", "1", "-ar", "16000", "-b:a", "48k", str(aud_path)],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
        audio_b64 = base64.b64encode(aud_path.read_bytes()).decode("utf-8")

        prompt = (
            "Listen to this Chinese video audio carefully. Transcribe every spoken dialogue segment, "
            "translate it into natural, expressive Khmer movie-dubbing dialogue, and identify whether the speaker is Male or Female. "
            "Return ONLY a valid JSON array (no markdown fences) where each item has: "
            '{"start": "MM:SS.ms", "end": "MM:SS.ms", "khmer": "...", "voice": "Male" or "Female"}. '
            "Example: [{\"start\": \"00:01.00\", \"end\": \"00:03.20\", \"khmer\": \"សួស្តីអ្នកនាង\", \"voice\": \"Male\"}]"
        )

        payload = {
            "contents": [{
                "parts": [
                    {"text": prompt},
                    {"inlineData": {"mimeType": "audio/mp3", "data": audio_b64}}
                ]
            }]
        }
        raw, err = call_gemini_generate(api_key, payload, timeout=(10, 90))
        if not raw:
            return jsonify({"error": f"Gemini error: {err}"}), 500
        raw = raw.strip()
        raw = re.sub(r"^```json\s*|\s*```$", "", raw, flags=re.MULTILINE).strip()
        subtitles = json.loads(raw)

        return jsonify({"job_id": job_id, "subtitles": subtitles})
    except Exception as e:
        return jsonify({"error": f"បកប្រែមិនជោគជ័យ: {str(e)}"}), 500
    finally:
        aud_path.unlink(missing_ok=True)


@app.route("/api/dub/generate_audio", methods=["POST"])
def dub_generate_audio():
    data = request.get_json(silent=True) or {}
    job_id = data.get("job_id") or uuid.uuid4().hex[:8]
    subtitles = data.get("subtitles") or []
    if not subtitles:
        return jsonify({"error": "គ្មានអត្ថបទសម្រាប់បង្កើតសំឡេង!"}), 400

    tts_dir = DOWNLOAD_DIR / f"tts_{job_id}"
    tts_dir.mkdir(exist_ok=True)

    async def synth_all():
        for i, sub in enumerate(subtitles):
            text = (sub.get("khmer") or "").strip()
            if not text:
                continue
            voice = "km-KH-PisethNeural" if sub.get("voice") == "Male" else "km-KH-SreymomNeural"
            out_file = tts_dir / f"line_{i}.mp3"
            comm = edge_tts.Communicate(text, voice)
            await comm.save(str(out_file))

    try:
        asyncio.run(synth_all())
        return jsonify({"ok": True, "count": len(subtitles)})
    except Exception as e:
        return jsonify({"error": f"បង្កើតសំឡេងមិនជោគជ័យ: {str(e)}"}), 500


@app.route("/api/dub/export", methods=["POST"])
def dub_export():
    data = request.get_json(silent=True) or {}
    job_id = data.get("job_id")
    subtitles = data.get("subtitles") or []
    bgm_vol = float(data.get("bgm_volume", 0.25))
    burn_subs = bool(data.get("burn_subs", True))

    vid_path = DOWNLOAD_DIR / f"dub_src_{job_id}.mp4"
    tts_dir = DOWNLOAD_DIR / f"tts_{job_id}"
    out_path = DOWNLOAD_DIR / f"NIT_TOOLS_Dubbed_{job_id}.mp4"
    srt_path = DOWNLOAD_DIR / f"subs_{job_id}.srt"

    if not vid_path.exists():
        return jsonify({"error": "រកមិនឃើញវីដេអូដើម! សូម Upload ម្តងទៀត។"}), 400

    try:
        # Write SRT file
        def to_srt_time(sec: float) -> str:
            h = int(sec // 3600)
            m = int((sec % 3600) // 60)
            s = int(sec % 60)
            ms = int((sec - int(sec)) * 1000)
            return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"

        with open(srt_path, "w", encoding="utf-8") as f:
            for idx, sub in enumerate(subtitles, 1):
                st = to_srt_time(parse_time_sec(sub["start"]))
                en = to_srt_time(parse_time_sec(sub["end"]))
                f.write(f"{idx}\n{st} --> {en}\n{sub['khmer']}\n\n")

        # Build ffmpeg filter_complex to mix original audio (ducked) + all TTS lines
        inputs = ["-i", str(vid_path)]
        filter_parts = [f"[0:a]volume={bgm_vol}[bgm]"]
        mix_labels = ["[bgm]"]

        input_idx = 1
        for i, sub in enumerate(subtitles):
            line_mp3 = tts_dir / f"line_{i}.mp3"
            if line_mp3.exists():
                delay_ms = max(0, int(parse_time_sec(sub["start"]) * 1000))
                inputs.extend(["-i", str(line_mp3)])
                filter_parts.append(f"[{input_idx}:a]adelay={delay_ms}|{delay_ms},volume=1.6[v{i}]")
                mix_labels.append(f"[v{i}]")
                input_idx += 1

        amix_inputs = "".join(mix_labels)
        filter_parts.append(f"{amix_inputs}amix=inputs={len(mix_labels)}:duration=first:dropout_transition=2[aout]")

        vf_args = []
        if burn_subs:
            srt_escaped = str(srt_path).replace("\\", "/").replace(":", "\\:")
            vf_args = ["-vf", f"subtitles='{srt_escaped}':force_style='FontName=Khmer OS Content,FontSize=18,PrimaryColour=&H00FFFFFF,BackColour=&H80000000,BorderStyle=4'"]

        cmd = [
            "ffmpeg", "-y", *inputs,
            "-filter_complex", ";".join(filter_parts),
            "-map", "0:v", "-map", "[aout]",
            *vf_args,
            "-c:v", "libx264", "-preset", "veryfast", "-c:a", "aac", "-shortest",
            str(out_path)
        ]
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        @after_this_request
        def cleanup(response):
            try:
                out_path.unlink(missing_ok=True)
                vid_path.unlink(missing_ok=True)
                srt_path.unlink(missing_ok=True)
                if tts_dir.exists():
                    for f in tts_dir.iterdir():
                        f.unlink(missing_ok=True)
                    tts_dir.rmdir()
            except OSError:
                pass
            return response

        return send_file(out_path, as_attachment=True)
    except Exception as e:
        return jsonify({"error": f"Export មិនជោគជ័យ: {str(e)}"}), 500


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=False)
