#!/usr/bin/env python3
"""iLovePaperless Media Downloader - original implementation.

Engine: yt-dlp + gallery-dl + ffmpeg (open source).
For media the user has the right to save only. No DRM bypass, no cookies.
"""
import json, os, re, shutil, socket, subprocess, threading, time, uuid, zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, unquote, parse_qs
import ipaddress

ROOT = Path(__file__).resolve().parent
JOBS = ROOT / "jobs"
JOBS.mkdir(exist_ok=True)
PORT = int(os.environ.get("PORT", "7860"))
ALLOWED_ORIGIN = os.environ.get("ALLOWED_ORIGIN", "https://ilovepaperless.blogspot.com")
MAX_SECONDS = int(os.environ.get("MAX_SECONDS", "7200"))
MAX_FILESIZE = os.environ.get("MAX_FILESIZE", "500M")
MAX_CONCURRENT = int(os.environ.get("MAX_CONCURRENT", "2"))
DAILY_JOB_CAP = int(os.environ.get("DAILY_JOB_CAP", "100"))
job_semaphore = threading.BoundedSemaphore(MAX_CONCURRENT)
rate_buckets = {}
daily = {"day": "", "count": 0}

def client_ip(handler):
    xff = handler.headers.get("X-Forwarded-For", "")
    return (xff.split(",")[0].strip() if xff else handler.client_address[0])

def rate_ok(key, limit, window=3600):
    now = time.time()
    with lock:
        hits = [t for t in rate_buckets.get(key, []) if now - t < window]
        if len(hits) >= limit:
            rate_buckets[key] = hits
            return False
        hits.append(now); rate_buckets[key] = hits
        return True

def daily_ok():
    today = time.strftime("%Y-%m-%d", time.gmtime())
    with lock:
        if daily["day"] != today:
            daily.update(day=today, count=0)
        if daily["count"] >= DAILY_JOB_CAP:
            return False
        daily["count"] += 1
        return True
jobs = {}
lock = threading.Lock()

def safe_url(url):
    if not isinstance(url, str) or len(url) > 2048:
        return False
    p = urlparse(url)
    if p.scheme not in ("http", "https") or not p.hostname:
        return False
    host = p.hostname.lower()
    if host in ("localhost",) or host.endswith(".local"):
        return False
    try:
        for info in socket.getaddrinfo(host, None):
            if not ipaddress.ip_address(info[4][0]).is_global:
                return False
    except Exception:
        return False
    return True

def run(cmd, cwd, timeout=1800):
    return subprocess.run(cmd, cwd=str(cwd), stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, text=True, timeout=timeout)

def ytdlp_info(url):
    r = run(["yt-dlp", "-J", "--no-playlist", "--no-warnings", url], ROOT, timeout=120)
    if r.returncode != 0:
        raise RuntimeError((r.stdout or "Could not read this link")[-500:])
    d = json.loads(r.stdout)
    formats = []
    for f in d.get("formats") or []:
        if f.get("height"):
            formats.append({"id": f.get("format_id"), "height": f.get("height"),
                            "ext": f.get("ext"), "size": f.get("filesize") or f.get("filesize_approx")})
    heights = sorted({f["height"] for f in formats if f["height"]}, reverse=True)
    return {"title": d.get("title"), "thumbnail": d.get("thumbnail"),
            "duration": d.get("duration"), "uploader": d.get("uploader"),
            "extractor": d.get("extractor_key"), "heights": heights}

def _do_job(job_id, req):
    job_dir = JOBS / job_id
    job_dir.mkdir(parents=True, exist_ok=True)
    def setj(**kw):
        with lock:
            jobs[job_id].update(kw)
    try:
        setj(status="working", message="Downloading…")
        url, mode = req["url"], req.get("mode", "video")
        if mode != "photo":
            info = ytdlp_info(url)
            if info.get("duration") and info["duration"] > MAX_SECONDS:
                raise RuntimeError(f"Media longer than {MAX_SECONDS // 3600} hours is not supported")
        start, end = req.get("trim_start"), req.get("trim_end")
        section = []
        if start is not None or end is not None:
            s = float(start or 0); e = float(end) if end is not None else ""
            if e != "" and e <= s:
                raise RuntimeError("Trim end must be after trim start")
            section = ["--download-sections", f"*{s}-{e}", "--force-keyframes-at-cuts"]
        out = str(job_dir / "%(title).80s.%(ext)s")
        common = ["yt-dlp", "--no-playlist", "--no-warnings", "--restrict-filenames",
                  "--max-filesize", MAX_FILESIZE, "--socket-timeout", "30", "--retries", "3", "-o", out] + section
        if mode == "photo":
            r = run(["gallery-dl", "--range", "1-100", "-D", str(job_dir), url], job_dir, timeout=300)
            if r.returncode != 0:
                raise RuntimeError((r.stdout or "Photo download failed")[-500:])
        elif mode == "audio":
            fmt = req.get("audio_format", "mp3")
            if fmt not in ("mp3", "m4a", "aac", "opus", "ogg", "wav"):
                fmt = "mp3"
            r = run(common + ["-x", "--audio-format", fmt, "--audio-quality", "0",
                              "--embed-thumbnail", "--embed-metadata", url], job_dir)
            if r.returncode != 0:
                raise RuntimeError((r.stdout or "Audio download failed")[-500:])
        elif mode in ("video", "mute", "gif"):
            h = req.get("quality")
            if mode == "mute":
                sel = f"bv*[height<={int(h)}]/bv*" if h else "bv*"
            else:
                sel = (f"bv*[height<={int(h)}][vcodec^=avc1]+ba[ext=m4a]/"
                       f"b[height<={int(h)}]/bv*[height<={int(h)}]+ba/b") if h else \
                      "bv*[vcodec^=avc1]+ba[ext=m4a]/b/bv*+ba"
            r = run(common + ["-f", sel, "--merge-output-format", "mp4", url], job_dir)
            if r.returncode != 0:
                raise RuntimeError((r.stdout or "Video download failed")[-500:])
            if mode == "gif":
                src = max(job_dir.glob("*.*"), key=lambda p: p.stat().st_mtime)
                gif = job_dir / (src.stem + ".gif")
                dur = min(60, float(end or 10) - float(start or 0)) if end else 10
                r = run(["ffmpeg", "-y", "-i", str(src), "-t", str(max(1, dur)),
                         "-vf", "fps=12,scale=480:-1:flags=lanczos,split[s0][s1];[s0]palettegen[p];[s1][p]paletteuse",
                         str(gif)], job_dir, timeout=600)
                if r.returncode != 0:
                    raise RuntimeError("GIF conversion failed")
                src.unlink(missing_ok=True)
        else:
            raise RuntimeError("Unknown mode")
        files = [p for p in job_dir.rglob("*") if p.is_file()]
        if len(files) > 100 or sum(p.stat().st_size for p in files) > 500 * 1024 * 1024:
            raise RuntimeError("Download is larger than the 500 MB limit")
        if not files:
            raise RuntimeError("No file was produced")
        if len(files) > 1:
            zpath = job_dir / "ilovepaperless-download.zip"
            with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
                for p in files:
                    z.write(p, p.relative_to(job_dir))
            for p in files:
                p.unlink(missing_ok=True)
            files = [zpath]
        f = files[0]
        setj(status="done", message="Ready", file=f.name, size=f.stat().st_size,
             download=f"/api/file/{job_id}")
        # self-delete after 1 hour
        threading.Timer(3600, lambda: shutil.rmtree(job_dir, ignore_errors=True)).start()
    except Exception as e:
        setj(status="error", message=str(e)[-500:])
        shutil.rmtree(job_dir, ignore_errors=True)
    finally:
        threading.Timer(3900, lambda: jobs.pop(job_id, None)).start()

def do_job(job_id, req):
    if not job_semaphore.acquire(timeout=5):
        with lock:
            jobs[job_id].update(status="error", message="Server busy, try again in a few minutes")
        return
    try:
        _do_job(job_id, req)
    finally:
        job_semaphore.release()

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def cors(self):
        origin = self.headers.get("Origin", "")
        self.send_header("Access-Control-Allow-Origin",
                         origin if origin in (ALLOWED_ORIGIN, "http://localhost:7860",
                                              "http://127.0.0.1:7860") else ALLOWED_ORIGIN)
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Access-Control-Allow-Methods", "GET,POST,OPTIONS")
    def send_json(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code); self.cors()
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body))); self.end_headers()
        self.wfile.write(body)
    def do_OPTIONS(self):
        self.send_response(204); self.cors(); self.end_headers()
    def read_json(self):
        n = int(self.headers.get("Content-Length", "0"))
        if n < 0 or n > 16384:
            raise ValueError("request too large")
        return json.loads(self.rfile.read(n) or b"{}")
    def do_GET(self):
        p = urlparse(self.path).path
        if p in ("/", "/index.html"):
            f = ROOT / "static" / "index.html"
            data = (f if f.exists() else ROOT / "index.html").read_bytes()
            self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data))); self.end_headers()
            self.wfile.write(data); return
        if p == "/api/health":
            return self.send_json(200, {"ok": True, "service": "ilovepaperless-media"})
        m = re.match(r"^/api/job/([a-f0-9-]+)$", p)
        if m:
            with lock: j = jobs.get(m.group(1))
            return self.send_json(200 if j else 404, j or {"error": "job not found"})
        m = re.match(r"^/api/file/([a-f0-9-]+)$", p)
        if m:
            d = JOBS / m.group(1)
            files = [x for x in d.glob("*") if x.is_file()] if d.exists() else []
            if not files:
                return self.send_json(404, {"error": "file expired or not found"})
            f = files[0]; data_len = f.stat().st_size
            self.send_response(200); self.cors()
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Disposition", f'attachment; filename="{f.name}"')
            self.send_header("Content-Length", str(data_len)); self.end_headers()
            with open(f, "rb") as fh:
                shutil.copyfileobj(fh, self.wfile)
            return
        self.send_json(404, {"error": "not found"})
    def _compress_mp3(self, parsed):
        q = parse_qs(parsed.query)
        try:
            bitrate = int(q.get("bitrate", ["96"])[0])
            channels = int(q.get("channels", ["0"])[0])
        except ValueError:
            return self.send_json(400, {"error": "bad bitrate/channels"})
        if bitrate not in (32, 48, 64, 96, 128, 160, 192, 256, 320):
            return self.send_json(400, {"error": "bitrate must be 32-320 kbps"})
        if channels not in (0, 1, 2):
            return self.send_json(400, {"error": "channels must be 0, 1 or 2"})
        n = int(self.headers.get("Content-Length", "0"))
        if n <= 0 or n > 200 * 1024 * 1024:
            return self.send_json(400, {"error": "MP3 file must be 1 byte - 200 MB"})
        name = re.sub(r"[^A-Za-z0-9._-]+", "-", unquote(q.get("filename", ["audio.mp3"])[0]))[:80]
        stem = Path(name).stem or "audio"
        job_id = str(uuid.uuid4()); d = JOBS / job_id; d.mkdir(parents=True)
        src = d / "input-audio"; out = d / f"{stem}-compressed-{bitrate}kbps.mp3"
        remaining = n
        with open(src, "wb") as fh:
            while remaining > 0:
                chunk = self.rfile.read(min(1024 * 1024, remaining))
                if not chunk: break
                fh.write(chunk); remaining -= len(chunk)
        cmd = ["ffmpeg", "-y", "-i", str(src), "-vn", "-codec:a", "libmp3lame",
               "-b:a", f"{bitrate}k"]
        if channels: cmd += ["-ac", str(channels)]
        cmd.append(str(out))
        r = run(cmd, d, timeout=1800)
        src.unlink(missing_ok=True)
        if r.returncode != 0 or not out.exists():
            shutil.rmtree(d, ignore_errors=True)
            return self.send_json(422, {"error": "Could not compress this audio file"})
        size = out.stat().st_size
        self.send_response(200); self.cors()
        self.send_header("Content-Type", "audio/mpeg")
        self.send_header("Content-Disposition", f'attachment; filename="{out.name}"')
        self.send_header("X-Original-Size", str(n))
        self.send_header("X-Compressed-Size", str(size))
        self.send_header("Access-Control-Expose-Headers", "X-Original-Size,X-Compressed-Size")
        self.send_header("Content-Length", str(size)); self.end_headers()
        with open(out, "rb") as fh:
            shutil.copyfileobj(fh, self.wfile)
        shutil.rmtree(d, ignore_errors=True)
        return
    def do_POST(self):
        parsed = urlparse(self.path); p = parsed.path
        if p == "/api/compress-mp3":
            if not rate_ok("compress:" + client_ip(self), 6):
                return self.send_json(429, {"error": "Too many requests, try again later"})
            if not job_semaphore.acquire(timeout=5):
                return self.send_json(429, {"error": "Server busy, try again in a few minutes"})
            try:
                return self._compress_mp3(parsed)
            finally:
                job_semaphore.release()
        try:
            req = self.read_json()
        except Exception:
            return self.send_json(400, {"error": "bad JSON"})
        if not safe_url(req.get("url", "")):
            return self.send_json(400, {"error": "Paste a valid public http/https link"})
        if p == "/api/info":
            if not rate_ok("info:" + client_ip(self), 30):
                return self.send_json(429, {"error": "Too many requests, try again later"})
            try:
                return self.send_json(200, ytdlp_info(req["url"]))
            except Exception as e:
                return self.send_json(422, {"error": str(e)[-500:]})
        if p == "/api/download":
            if req.get("rights_confirmed") is not True:
                return self.send_json(400, {"error": "Confirm you have the right to save this media"})
            if not rate_ok("download:" + client_ip(self), 6):
                return self.send_json(429, {"error": "Download limit reached, try again later"})
            if not daily_ok():
                return self.send_json(429, {"error": "Daily download limit reached, try again tomorrow"})
            job_id = str(uuid.uuid4())
            with lock:
                jobs[job_id] = {"status": "queued", "message": "Queued"}
            threading.Thread(target=do_job, args=(job_id, req), daemon=True).start()
            return self.send_json(202, {"job_id": job_id})
        self.send_json(404, {"error": "not found"})

if __name__ == "__main__":
    print(f"iLovePaperless Media Downloader on :{PORT}")
    ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()
