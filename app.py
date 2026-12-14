import os
import re
import uuid
from pathlib import Path
import requests
from flask import Flask, render_template, request, jsonify, send_file, after_this_request
import yt_dlp

app = Flask(__name__)
DOWNLOAD_DIR = Path(__file__).parent / "downloads"
DOWNLOAD_DIR.mkdir(exist_ok=True)


def detect_platform(url: str) -> str:
    u = url.lower()
    if "youtube.com" in u or "youtu.be" in u:
        return "YouTube"
    if "tiktok.com" in u:
        return "TikTok"
    if "facebook.com" in u or "fb.watch" in u or "fb.com" in u:
        return "Facebook"
    return "Video"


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

        return jsonify({
            "platform": detect_platform(url),
            "title": info.get("title") or "Untitled Video",
            "author": info.get("uploader") or info.get("channel") or "Unknown",
            "duration": format_duration(info.get("duration")),
            "thumbnail": info.get("thumbnail") or "",
            "qualities": qualities,
        })
    except Exception as e:
        return jsonify({"error": f"មិនអាចវិភាគវីដេអូបានទេ: {str(e)}"}), 500


@app.route("/api/download", methods=["GET"])
def download():
    url = (request.args.get("url") or "").strip()
    quality = (request.args.get("quality") or "1080p").strip()
    if not url:
        return jsonify({"error": "Missing URL"}), 400

    job_id = uuid.uuid4().hex[:8]
    out_tmpl = str(DOWNLOAD_DIR / f"NIT_TOOLS_{job_id}_%(title).60s.%(ext)s")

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

        return send_file(filename, as_attachment=True)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/chat", methods=["POST"])
def chat():
    data = request.get_json(silent=True) or {}
    message = (data.get("message") or "").strip()
    lang = data.get("lang", "km")
    if not message:
        return jsonify({"reply": "សូមសរសេរសំណួររបស់អ្នក!" if lang == "km" else "Please enter a message!"}), 400

    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if api_key:
        try:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={api_key}"
            sys_prompt = "You are NIT AI, the helpful Khmer & English assistant for NIT TOOLS video downloader website. Keep answers concise and friendly."
            payload = {
                "contents": [{"parts": [{"text": f"{sys_prompt}\nUser: {message}"}]}]
            }
            resp = requests.post(url, json=payload, timeout=15)
            if resp.ok:
                j = resp.json()
                reply = j["candidates"][0]["content"]["parts"][0]["text"]
                return jsonify({"reply": reply})
        except Exception:
            pass

    # Built-in smart fallback if GEMINI_API_KEY is not configured
    m = message.lower()
    if "tiktok" in m or "logo" in m or "watermark" in m:
        reply = "ដើម្បីទាញយក TikTok គ្មាន Logo៖ បិទភ្ជាប់ Link TikTok -> ចុច វិភាគវីដេអូ -> ធីក 'លុប Logo TikTok' រួចទាញយក!" if lang == "km" else "Paste your TikTok URL, click Analyze, keep 'Remove TikTok Logo' checked, and download!"
    elif "4k" in m or "1080" in m or "ffmpeg" in m:
        reply = "វីដេអូ 4K និង 1080p ប្រើ FFmpeg លើ Server ដើម្បីបញ្ចូលរូបភាព និងសំឡេងឱ្យច្បាស់ល្អ។" if lang == "km" else "4K and 1080p streams use FFmpeg on the server to merge crisp video and audio."
    elif "mp3" in m or "audio" in m or "សំឡេង" in m:
        reply = "ជ្រើសរើសកាត 'Audio Only (320 kbps • MP3)' បន្ទាប់ពីវិភាគវីដេអូរួច ដើម្បីទាញយកតែសំឡេង។" if lang == "km" else "Pick the 'Audio Only (320 kbps • MP3)' card after analyzing to download audio only."
    else:
        reply = "សួស្តី! NIT TOOLS គាំទ្រ YouTube, TikTok និង Facebook (360p ដល់ 4K និង MP3)។ តើអ្នកត្រូវការជំនួយអ្វីដែរ?" if lang == "km" else "NIT TOOLS supports YouTube, TikTok, and Facebook (360p to 4K & MP3). How can I help?"
    return jsonify({"reply": reply})


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=False)
