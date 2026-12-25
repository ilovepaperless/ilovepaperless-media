# iLovePaperless Media Downloader

Original implementation with the same core functions as the reference tool:
paste link → Video / Audio (MP3, M4A, AAC, Opus, OGG, WAV) / Mute / GIF /
Photos-carousel ZIP, quality choice, trim start/end, MP3 compressor
(upload audio → 32-320 kbps, mono/stereo), no sign-up, no watermark,
server file auto-deleted within 1 hour.

Engine (open source): yt-dlp + gallery-dl + ffmpeg — 1,400+ sites.
Reference site code/design/text was NOT copied.

## Why Blogger alone cannot run it
ilovepaperless.blogspot.com is static HTML/JS only. It cannot run yt-dlp,
ffmpeg, or store/serve downloaded files. The tool needs one small server
(the backend in this folder). The Blogger page is the front door; it calls
the backend API.

## Run locally
    pip install -r requirements.txt   # plus ffmpeg installed
    python app.py                     # http://localhost:7860

## Deploy (pick one)
- Docker host / VPS: `docker build -t ilp-media . && docker run -p 7860:7860 ilp-media`
- Render FREE (no card): connect Git repo with this folder, render.yaml included.
  Limits: 512MB RAM, 0.1 CPU, sleeps after 15 min idle (~1 min wake),
  5 GB/month bandwidth. Good for start/test, small for public downloader.
- Hugging Face Spaces Docker: use HF-SPACE-README.md as README.md.
  NOTE 2026-12-25: HF Docker/Gradio Spaces on cpu-basic now require PRO
  paid plan for personal accounts - NOT free anymore. Static Spaces are free
  but cannot run yt-dlp/ffmpeg.
- Railway / Fly.io / VPS: deploy this Dockerfile, PORT from host.
- Oracle Cloud Always Free VPS: Docker as above + Caddy/Nginx HTTPS.

Set env `ALLOWED_ORIGIN=https://ilovepaperless.blogspot.com`.

## Put it on iLovePaperless (Blogger)
1. Deploy backend, get its HTTPS URL, e.g. https://ilp-media.example.com
2. In `blogger-page.html`, replace `https://YOUR-BACKEND-URL` with that URL.
3. Blogger → Pages → New page "Media Downloader" → HTML view → paste → Publish.
4. Add a "Media Downloader" card/link on the homepage tools grid.

## Safeguards built in
Rights confirmation required, public http/https links only, private/local
addresses blocked, no cookies accepted, no DRM bypass, 2GB cap, files
auto-deleted within 1 hour. Only download media you have the right to save.

## MP3 Compressor on Blogger without backend
`blogger-mp3-compressor.html` runs 100% in the visitor browser
(WebAudio + lamejs): paste into a Blogger Page (HTML view) and publish.
File never uploads. The backend `/api/compress-mp3` version handles
bigger files (up to 200 MB) with ffmpeg.
