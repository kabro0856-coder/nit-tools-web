import os
import re
import time
import uuid
import shutil
import threading
import tempfile
from urllib.parse import urlparse, quote
from flask import Flask, request, jsonify, send_from_directory, send_file, Response, after_this_request
from flask_cors import CORS
import yt_dlp

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PUBLIC_DIR = os.path.join(BASE_DIR, "public")
FFMPEG_PATH = shutil.which("ffmpeg") or ""

DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/128.0.0.0 Safari/537.36"
)

app = Flask(__name__, static_folder=PUBLIC_DIR, static_url_path="")
CORS(app)

JOBS = {}
JOBS_LOCK = threading.Lock()
JOB_TTL_SECONDS = 1800  # 30 minutes

def cleanup_old_jobs():
    now = time.time()
    to_delete = []
    with JOBS_LOCK:
        for jid, job in JOBS.items():
            if now - job.get("created_at", now) > JOB_TTL_SECONDS:
                to_delete.append((jid, job.get("tmp_dir")))
        for jid, _ in to_delete:
            JOBS.pop(jid, None)
    for _, tmp_dir in to_delete:
        if tmp_dir and os.path.isdir(tmp_dir):
            shutil.rmtree(tmp_dir, ignore_errors=True)

def sanitize_filename(name: str) -> str:
    name = re.sub(r'[\\/*?:"<>|\r\n]+', "", name or "video").strip()
    return name[:100] or "video"

def detect_platform(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    if "tiktok" in host:
        return "TikTok"
    if "youtube" in host or "youtu.be" in host:
        return "YouTube"
    if "facebook" in host or "fb.watch" in host or "fb.com" in host:
        return "Facebook"
    if "instagram" in host:
        return "Instagram"
    if "twitter" in host or "x.com" in host:
        return "X (Twitter)"
    if "douyin" in host:
        return "Douyin"
    if "pinterest" in host or "pin.it" in host:
        return "Pinterest"
    if "vimeo" in host:
        return "Vimeo"
    return "Other"

def format_duration(seconds) -> str:
    if not seconds:
        return "00:00"
    seconds = int(seconds)
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"

def format_bytes_rate(bps) -> str:
    if not bps:
        return ""
    if bps >= 1024 * 1024:
        return f"{bps / (1024 * 1024):.1f} MB/s"
    if bps >= 1024:
        return f"{bps / 1024:.0f} KB/s"
    return f"{int(bps)} B/s"

def format_eta(eta) -> str:
    if eta is None:
        return ""
    eta = int(eta)
    if eta <= 0:
        return "0s"
    m, s = divmod(eta, 60)
    return f"{m}m {s:02d}s" if m else f"{s}s"

def base_ydl_opts() -> dict:
    opts = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "geo_bypass": True,
        "retries": 5,
        "fragment_retries": 5,
        "socket_timeout": 30,
        "http_headers": {"User-Agent": DEFAULT_UA},
    }
    if FFMPEG_PATH:
        opts["ffmpeg_location"] = FFMPEG_PATH
    return opts

def build_format_selector(fmt: str, has_ffmpeg: bool) -> dict:
    opts = {}
    if fmt == "audio_mp3":
        if has_ffmpeg:
            opts["format"] = "bestaudio/best"
            opts["postprocessors"] = [{
                "key": "FFmpegExtractAudio",
                "preferredcodec": "mp3",
                "preferredquality": "192",
            }]
        else:
            opts["format"] = "bestaudio[ext=m4a]/bestaudio/best"
    elif fmt == "best_no_wm":
        opts["format"] = "best[ext=mp4]/best"
    elif fmt.startswith("video_"):
        height = fmt.replace("video_", "")
        if height.isdigit():
            h = int(height)
            if has_ffmpeg:
                opts["format"] = (
                    f"bestvideo[height<={h}][ext=mp4]+bestaudio[ext=m4a]/"
                    f"bestvideo[height<={h}]+bestaudio/"
                    f"best[height<={h}][ext=mp4]/best[height<={h}]/best"
                )
                opts["merge_output_format"] = "mp4"
            else:
                opts["format"] = (
                    f"best[height<={h}][ext=mp4]/"
                    f"best[height<={h}]/"
                    f"best[ext=mp4]/best"
                )
        else:
            opts["format"] = "best[ext=mp4]/best"
    else:
        if has_ffmpeg:
            opts["format"] = "bestvideo[ext=mp4]+bestaudio[ext=m4a]/bestvideo+bestaudio/best[ext=mp4]/best"
            opts["merge_output_format"] = "mp4"
        else:
            opts["format"] = "best[ext=mp4]/best"
    return opts

def friendly_error(msg: str) -> str:
    low = (msg or "").lower()
    if "private" in low:
        return "វីដេអូនេះជា Private មិនអាចទាញយកបានទេ។"
    if "sign in" in low or "login" in low or "cookies" in low:
        return "វីដេអូនេះទាមទារឱ្យ Login ឬបញ្ជាក់អាយុ។"
    if "unsupported url" in low:
        return "មិនទាន់គាំទ្រតំណភ្ជាប់នេះនៅឡើយទេ សូមពិនិត្យ Link ម្តងទៀត។"
    if "unavailable" in low or "not available" in low:
        return "វីដេអូនេះត្រូវបានលុប ឬមិនអាចចូលមើលបានទេ។"
    return f"មិនអាចទាញយកបានទេ៖ {(msg or '')[:180]}"

def make_content_disposition(filename: str) -> str:
    ascii_fallback = re.sub(r'[^\x20-\x7E]+', '_', filename).strip(' _') or "NIT_Download.mp4"
    encoded = quote(filename, safe="")
    return f"attachment; filename=\"{ascii_fallback}\"; filename*=UTF-8''{encoded}"

@app.route("/")
def serve_index():
    return send_from_directory(PUBLIC_DIR, "index.html")

@app.route("/manifest.json")
def serve_manifest():
    return send_from_directory(PUBLIC_DIR, "manifest.json", mimetype="application/manifest+json")

@app.route("/sw.js")
def serve_sw():
    return send_from_directory(PUBLIC_DIR, "sw.js", mimetype="application/javascript")

@app.route("/logo.png")
def serve_logo():
    return send_from_directory(PUBLIC_DIR, "logo.png", mimetype="image/png")

@app.route("/api/health", methods=["GET"])
def health():
    global FFMPEG_PATH
    if not FFMPEG_PATH:
        FFMPEG_PATH = shutil.which("ffmpeg") or ""
    return jsonify({
        "status": "ok",
        "app": "NIT Download Web",
        "ffmpeg": bool(FFMPEG_PATH),
    })

@app.route("/api/info", methods=["POST"])
def get_video_info():
    cleanup_old_jobs()
    data = request.get_json(silent=True) or {}
    url = (data.get("url") or "").strip()
    if not url or not (url.startswith("http://") or url.startswith("https://")):
        return jsonify({"error": "សូមបញ្ចូលតំណភ្ជាប់ (URL) ដែលត្រឹមត្រូវ។"}), 400

    ydl_opts = base_ydl_opts()
    ydl_opts["skip_download"] = True

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=False)
    except Exception as exc:
        return jsonify({"error": friendly_error(str(exc))}), 400

    platform = detect_platform(url)
    title = info.get("title") or "វីដេអូគ្មានចំណងជើង"
    uploader = info.get("uploader") or info.get("channel") or platform
    thumbnail = info.get("thumbnail") or ""
    duration = format_duration(info.get("duration"))
    has_ffmpeg = bool(FFMPEG_PATH)
    formats_out = []

    if platform == "TikTok":
        formats_out.append({
            "id": "best_no_wm",
            "label": "MP4 គ្មាន Watermark (HD)",
            "type": "video",
            "quality": "HD",
            "ext": "mp4",
            "size": "ស្វ័យប្រវត្តិ",
        })

    seen_heights = set()
    raw_formats = info.get("formats") or []
    for f in sorted(raw_formats, key=lambda x: (x.get("height") or 0), reverse=True):
        h = f.get("height")
        vcodec = f.get("vcodec") or "none"
        acodec = f.get("acodec") or "none"
        if not has_ffmpeg and acodec == "none":
            continue
        if h and vcodec != "none" and h in (1080, 720, 480, 360) and h not in seen_heights:
            seen_heights.add(h)
            fs = f.get("filesize") or f.get("filesize_approx")
            size_str = f"{fs / (1024 * 1024):.1f} MB" if fs else "ស្វ័យប្រវត្តិ"
            formats_out.append({
                "id": f"video_{h}",
                "label": f"MP4 {h}p ({'Full HD' if h >= 1080 else 'HD' if h >= 720 else 'SD'})",
                "type": "video",
                "quality": f"{h}p",
                "ext": "mp4",
                "size": size_str,
            })

    if not formats_out:
        formats_out.append({
            "id": "best",
            "label": "MP4 គុណភាពល្អបំផុត (Best)",
            "type": "video",
            "quality": "Best",
            "ext": "mp4",
            "size": "ស្វ័យប្រវត្តិ",
        })

    formats_out.append({
        "id": "audio_mp3",
        "label": "MP3 សំឡេង (Audio)" if has_ffmpeg else "M4A សំឡេង (Audio)",
        "type": "audio",
        "quality": "192kbps" if has_ffmpeg else "Original",
        "ext": "mp3" if has_ffmpeg else "m4a",
        "size": "ស្វ័យប្រវត្តិ",
    })

    return jsonify({
        "url": url,
        "platform": platform,
        "title": title,
        "uploader": uploader,
        "thumbnail": thumbnail,
        "duration": duration,
        "ffmpeg": has_ffmpeg,
        "formats": formats_out,
    })

def run_download_job(job_id: str, url: str, fmt: str):
    tmp_dir = tempfile.mkdtemp(prefix="nit_web_")
    with JOBS_LOCK:
        if job_id not in JOBS:
            shutil.rmtree(tmp_dir, ignore_errors=True)
            return
        JOBS[job_id]["tmp_dir"] = tmp_dir
        JOBS[job_id]["status"] = "downloading"
        JOBS[job_id]["message"] = "កំពុងភ្ជាប់ទៅវេបសាយ..."

    def progress_hook(d):
        status = d.get("status")
        with JOBS_LOCK:
            job = JOBS.get(job_id)
            if not job:
                return
            if status == "downloading":
                total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                downloaded = d.get("downloaded_bytes") or 0
                pct = int(min(99, (downloaded / total) * 100)) if total > 0 else min(95, job.get("percent", 5) + 2)
                job["percent"] = max(job.get("percent", 0), pct)
                job["speed"] = format_bytes_rate(d.get("speed"))
                job["eta"] = format_eta(d.get("eta"))
                job["message"] = "កំពុងទាញយកវីដេអូ..."
            elif status == "finished":
                job["percent"] = 97
                job["speed"] = ""
                job["eta"] = ""
                job["status"] = "processing"
                job["message"] = "កំពុងផ្គុំ និងរៀបចំឯកសារ..."

    out_tpl = os.path.join(tmp_dir, f"%(title).80s_{job_id[:8]}.%(ext)s")
    ydl_opts = base_ydl_opts()
    ydl_opts.update(build_format_selector(fmt, bool(FFMPEG_PATH)))
    ydl_opts["outtmpl"] = out_tpl
    ydl_opts["progress_hooks"] = [progress_hook]

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=True)
            title = sanitize_filename(info.get("title") or "NIT_Download")

        files = [f for f in os.listdir(tmp_dir) if not f.endswith((".part", ".ytdl"))]
        if not files:
            raise RuntimeError("មិនអាចរក្សាទុកឯកសារបានទេ។")

        files.sort(key=lambda fn: os.path.getsize(os.path.join(tmp_dir, fn)), reverse=True)
        chosen = os.path.join(tmp_dir, files[0])
        ext = os.path.splitext(files[0])[1].lstrip(".").lower() or ("mp3" if fmt == "audio_mp3" else "mp4")
        download_name = f"{title}.{ext}"
        file_size = os.path.getsize(chosen)

        with JOBS_LOCK:
            if job_id in JOBS:
                JOBS[job_id].update({
                    "status": "done",
                    "percent": 100,
                    "speed": "",
                    "eta": "",
                    "message": "រួចរាល់! អាចរក្សាទុកចូល Photos ឬទាញយកបាន។",
                    "file_path": chosen,
                    "filename": download_name,
                    "ext": ext,
                    "size_bytes": file_size,
                })
    except Exception as exc:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        with JOBS_LOCK:
            if job_id in JOBS:
                JOBS[job_id].update({
                    "status": "error",
                    "message": friendly_error(str(exc)),
                })

@app.route("/api/start", methods=["POST"])
def start_download():
    cleanup_old_jobs()
    data = request.get_json(silent=True) or {}
    url = (data.get("url") or "").strip()
    fmt = (data.get("format") or "best").strip()

    if not url or not (url.startswith("http://") or url.startswith("https://")):
        return jsonify({"error": "តំណភ្ជាប់ (URL) មិនត្រឹមត្រូវ។"}), 400

    job_id = uuid.uuid4().hex
    with JOBS_LOCK:
        JOBS[job_id] = {
            "id": job_id,
            "status": "queued",
            "percent": 0,
            "speed": "",
            "eta": "",
            "message": "កំពុងចាប់ផ្តើម...",
            "created_at": time.time(),
            "tmp_dir": None,
            "file_path": None,
            "filename": None,
            "ext": None,
            "size_bytes": 0,
        }

    t = threading.Thread(target=run_download_job, args=(job_id, url, fmt), daemon=True)
    t.start()
    return jsonify({"job_id": job_id})

@app.route("/api/progress/<job_id>", methods=["GET"])
def get_progress(job_id: str):
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if not job:
            return jsonify({"error": "រកមិនឃើញការទាញយកនេះទេ។"}), 404
        return jsonify({
            "id": job["id"],
            "status": job["status"],
            "percent": job["percent"],
            "speed": job["speed"],
            "eta": job["eta"],
            "message": job["message"],
            "filename": job["filename"],
            "ext": job["ext"],
            "size_bytes": job.get("size_bytes", 0),
        })

@app.route("/api/file/<job_id>", methods=["GET"])
def serve_job_file(job_id: str):
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if not job or job.get("status") != "done" or not job.get("file_path"):
            return jsonify({"error": "ឯកសារមិនទាន់រួចរាល់ទេ។"}), 404
        file_path = job["file_path"]
        filename = job.get("filename") or "NIT_Download.mp4"
        ext = job.get("ext") or "mp4"

    if not os.path.isfile(file_path):
        return jsonify({"error": "រកមិនឃើញឯកសារនៅលើ Server ទេ (សូមទាញយកម្តងទៀត)។"}), 404

    mime_map = {
        "mp4": "video/mp4",
        "webm": "video/webm",
        "mkv": "video/x-matroska",
        "mp3": "audio/mpeg",
        "m4a": "audio/mp4",
    }
    mime = mime_map.get(ext, "application/octet-stream")
    # Keep file available during TTL so user can tap both "Save to Photos" and "Download File"
    resp = send_file(file_path, mimetype=mime, as_attachment=True)
    resp.headers["Content-Disposition"] = make_content_disposition(filename)
    return resp

@app.route("/api/download", methods=["GET"])
def download_video_legacy():
    url = (request.args.get("url") or "").strip()
    fmt = (request.args.get("format") or "best").strip()
    if not url or not (url.startswith("http://") or url.startswith("https://")):
        return jsonify({"error": "Invalid URL"}), 400

    tmp_dir = tempfile.mkdtemp(prefix="nit_web_")
    job_id = uuid.uuid4().hex[:8]
    out_tpl = os.path.join(tmp_dir, f"%(title).80s_{job_id}.%(ext)s")
    ydl_opts = base_ydl_opts()
    ydl_opts.update(build_format_selector(fmt, bool(FFMPEG_PATH)))
    ydl_opts["outtmpl"] = out_tpl

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=True)
            title = sanitize_filename(info.get("title") or "NIT_Download")
    except Exception as exc:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        return jsonify({"error": friendly_error(str(exc))}), 500

    files = [f for f in os.listdir(tmp_dir) if not f.endswith((".part", ".ytdl"))]
    if not files:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        return jsonify({"error": "No output file created"}), 500

    file_path = os.path.join(tmp_dir, files[0])
    ext = os.path.splitext(files[0])[1].lstrip(".").lower() or "mp4"
    download_name = f"{title}.{ext}"
    mime = "audio/mpeg" if ext == "mp3" else "audio/mp4" if ext == "m4a" else "video/mp4"

    @after_this_request
    def cleanup(response):
        shutil.rmtree(tmp_dir, ignore_errors=True)
        return response

    def generate():
        with open(file_path, "rb") as fh:
            while True:
                chunk = fh.read(64 * 1024)
                if not chunk:
                    break
                yield chunk

    return Response(
        generate(),
        mimetype=mime,
        headers={"Content-Disposition": make_content_disposition(download_name)},
    )

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=False)
