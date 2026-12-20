import json
import os
import re
import subprocess
from io import BytesIO
from pathlib import Path
import requests
from PIL import Image, ImageDraw, ImageEnhance, ImageFont, ImageOps
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

GEMINI_KEY = os.environ["GEMINI_API_KEY"]
VOICE = "en-US-ChristopherNeural"
OUT = Path("build")
OUT.mkdir(exist_ok=True)

BAD_WORDS = (
    "logo", "icon", "flag", "coat of arms", "coat_of_arms", "seal",
    "signature", "stamp", "emblem", "locator", "blank map", "svg",
    "symbol", "diagram", "chart", "graph", "plaque"
)


def find_bold_font(size: int) -> ImageFont.FreeTypeFont:
    candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        "C:/Windows/Fonts/arialbd.ttf",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    ]
    for path in candidates:
        if Path(path).exists():
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()


def generate_script(topic: str, fmt: str) -> dict:
    is_short = fmt == "short"
    length_guide = "125-155 words (42-55 seconds)" if is_short else "900-1100 words (6-8 minutes)"
    scenes_count = "8" if is_short else "14"
    prompt = f"""
You are a top viral English YouTube history documentary writer.
Topic: "{topic}".
Target length: {length_guide}.

Rules for MAXIMUM YouTube algorithm retention:
1. First sentence MUST be a shocking, mysterious, or high-stakes hook. NO greetings, NO "In this video", NO "Welcome back".
2. Use short, punchy, dramatic sentences with open curiosity loops.
3. Every scene must deliver a concrete historical fact, date, person, or twist.
4. For Shorts, end with a sharp twist that makes viewers replay.

Return ONLY valid JSON (no markdown fences):
{{
  "title": "Curiosity-gap title under 65 chars",
  "thumbnail_text": "2-4 ALL CAPS words (e.g. THE FATAL MISTAKE)",
  "description": "Engaging 2-3 sentence SEO summary + relevant hashtags",
  "tags": ["history", "documentary", "world history", "ancient history", "history facts"],
  "scenes": [
    {{
      "narration": "Short spoken lines for this scene",
      "image_query": "2-4 word historical painting or photo query (e.g. Fall of Constantinople painting)"
    }}
  ]
}}
Generate exactly {scenes_count} scenes. Every scene MUST have both "narration" and "image_query".
"""
    models_resp = requests.get(
        f"https://generativelanguage.googleapis.com/v1beta/models?key={GEMINI_KEY}",
        timeout=30,
    )
    models_resp.raise_for_status()
    candidates = [
        m["name"] for m in models_resp.json().get("models", [])
        if "generateContent" in m.get("supportedGenerationMethods", [])
        and "flash" in m["name"].lower()
        and not any(x in m["name"].lower() for x in ["tts", "image", "audio", "omni", "2.5", "2.0", "1.5"])
    ]
    candidates.sort(key=lambda n: ("preview" in n.lower(), n))

    resp = None
    for model_name in candidates:
        print(f"Sinab ko‘rilmoqda: {model_name}")
        url = f"https://generativelanguage.googleapis.com/v1beta/{model_name}:generateContent?key={GEMINI_KEY}"
        r = requests.post(url, json={"contents": [{"parts": [{"text": prompt}]}]}, timeout=120)
        if r.status_code == 200:
            resp = r
            print(f"Muvaffaqiyatli model: {model_name}")
            break
        print(f"O‘tkazib yuborildi ({r.status_code}): {model_name}")

    if resp is None:
        raise RuntimeError("Hech qaysi bepul Flash model javob bermadi.")

    raw = resp.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
    raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.IGNORECASE).strip()
    match = re.search(r"\{.*\}", raw, flags=re.DOTALL)
    if match:
        raw = match.group(0)
    data = json.loads(raw)
    data.setdefault("title", topic)
    data.setdefault("description", f"{topic} #history #documentary")
    data.setdefault("tags", ["history", "documentary"])
    data.setdefault("thumbnail_text", topic[:24].upper())
    return data


def make_gradient_fallback(dest: Path, target_w: int, target_h: int):
    """Zaxira sifatida chiroyli qorong‘u-oltin tarixiy fon yaratadi."""
    img = Image.new("RGB", (target_w, target_h), (24, 20, 16))
    draw = ImageDraw.Draw(img)
    for y in range(target_h):
        r = int(20 + 28 * (1 - y / target_h))
        g = int(17 + 20 * (1 - y / target_h))
        b = int(16 + 14 * (1 - y / target_h))
        draw.line([(0, y), (target_w, y)], fill=(r, g, b))
    img.save(dest, "JPEG", quality=95)


def save_clean_rgb_image(raw_bytes: bytes, dest: Path, target_w: int, target_h: int) -> bool:
    try:
        img = Image.open(BytesIO(raw_bytes))
        if img.width < 700 or img.height < 420:
            return False
        if img.mode in ("RGBA", "LA", "P"):
            bg = Image.new("RGB", img.size, (18, 18, 22))
            rgba = img.convert("RGBA")
            bg.paste(rgba, mask=rgba.split()[3])
            img = bg
        else:
            img = img.convert("RGB")

        img = ImageOps.fit(img, (target_w, target_h), method=Image.Resampling.LANCZOS, centering=(0.5, 0.45))
        img = ImageEnhance.Contrast(img).enhance(1.08)
        img = ImageEnhance.Color(img).enhance(1.10)
        img = ImageEnhance.Sharpness(img).enhance(1.12)
        img.save(dest, "JPEG", quality=95)
        return True
    except Exception:
        return False


def download_history_image(query: str, dest: Path, target_w: int, target_h: int, used_urls: set) -> bool:
    headers = {"User-Agent": "HistoryAutoBot/3.1 (https://github.com/example/yt-history-bot)"}
    params = {
        "action": "query",
        "format": "json",
        "generator": "search",
        "gsrnamespace": 6,
        "gsrlimit": 15,
        "gsrsearch": f"{query} filetype:bitmap",
        "prop": "imageinfo",
        "iiprop": "url|size|mime",
        "iiurlwidth": 2000,
    }
    try:
        r = requests.get("https://commons.wikimedia.org/w/api.php", params=params, headers=headers, timeout=30)
        pages = r.json().get("query", {}).get("pages", {})
        for p in pages.values():
            title_low = p.get("title", "").lower()
            if any(bw in title_low for bw in BAD_WORDS):
                continue
            info = p.get("imageinfo", [{}])[0]
            mime = info.get("mime", "")
            if mime not in ("image/jpeg", "image/png", "image/webp"):
                continue
            if info.get("width", 0) < 700 or info.get("height", 0) < 420:
                continue
            img_url = info.get("thumburl") or info.get("url")
            if not img_url or img_url in used_urls:
                continue
            img_resp = requests.get(img_url, headers=headers, timeout=30)
            if img_resp.status_code == 200 and len(img_resp.content) > 25_000:
                if save_clean_rgb_image(img_resp.content, dest, target_w, target_h):
                    used_urls.add(img_url)
                    return True
    except Exception as e:
        print(f"Rasm yuklashda ogohlantirish ({query}): {e}")
    return False


def make_tts(text: str, mp3_path: Path, vtt_path: Path):
    subprocess.run([
        "edge-tts", "--voice", VOICE, "--rate=+2%",
        "--text", text,
        "--write-media", str(mp3_path),
        "--write-subtitles", str(vtt_path),
    ], check=True)


def audio_duration(path: Path) -> float:
    out = subprocess.check_output([
        "ffprobe", "-v", "error", "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1", str(path)
    ]).decode().strip()
    return float(out)


def wrap_words(text: str, max_chars: int = 22) -> str:
    words = text.split()
    lines, cur = [], []
    for w in words:
        if sum(len(x) for x in cur) + len(cur) + len(w) <= max_chars:
            cur.append(w)
        else:
            if cur:
                lines.append(" ".join(cur))
            cur = [w]
    if cur:
        lines.append(" ".join(cur))
    return r"\N".join(lines[:2])


def make_scene_ass(text: str, duration: float, ass_path: Path, is_short: bool):
    w, h = (1080, 1920) if is_short else (1920, 1080)
    font_size = 76 if is_short else 52
    margin_v = 360 if is_short else 85
    max_chars = 18 if is_short else 40

    words = text.strip().split()
    chunk_size = 4 if is_short else 8
    chunks = [" ".join(words[i:i + chunk_size]) for i in range(0, len(words), chunk_size)]
    if not chunks:
        chunks = [text.strip()]

    step = duration / len(chunks)

    def fmt_time(sec: float) -> str:
        cs = int(round(sec * 100))
        hrs, rem = divmod(cs, 360000)
        mins, rem = divmod(rem, 6000)
        secs, cent = divmod(rem, 100)
        return f"{hrs}:{mins:02d}:{secs:02d}.{cent:02d}"

    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {w}
PlayResY: {h}

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Viral,DejaVu Sans,{font_size},&H0000E5FF,&H00FFFFFF,&H00000000,&H99000000,-1,0,0,0,100,100,1,0,1,5,3,2,60,60,{margin_v},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = []
    for idx, ch in enumerate(chunks):
        t0 = fmt_time(idx * step)
        t1 = fmt_time(min((idx + 1) * step, duration))
        clean = ch.upper() if is_short else ch
        clean = wrap_words(clean, max_chars=max_chars)
        lines.append(f"Dialogue: 0,{t0},{t1},Viral,,0,0,0,,{clean}")
    ass_path.write_text(header + "\n".join(lines), encoding="utf-8")


def create_thumbnail(bg_image: Path, text: str, dest: Path):
    img = Image.open(bg_image).convert("RGB")
    img = ImageOps.fit(img, (1280, 720), method=Image.Resampling.LANCZOS, centering=(0.5, 0.45))
    img = ImageEnhance.Contrast(img).enhance(1.22)
    img = ImageEnhance.Color(img).enhance(1.18)
    img = ImageEnhance.Brightness(img).enhance(0.88)

    overlay = Image.new("RGBA", (1280, 720), (0, 0, 0, 0))
    draw_ov = ImageDraw.Draw(overlay)
    for y in range(720):
        alpha = int(210 * max(0, (y - 260) / 460))
        draw_ov.line([(0, y), (1280, y)], fill=(0, 0, 0, alpha))
    img = Image.alpha_composite(img.convert("RGBA"), overlay).convert("RGB")

    draw = ImageDraw.Draw(img)
    words = text.upper().split()
    lines = [" ".join(words[:2]), " ".join(words[2:])] if len(words) > 2 else [" ".join(words)]
    lines = [ln for ln in lines if ln.strip()]

    font = find_bold_font(112 if len(lines) == 2 else 128)
    total_h = sum(draw.textbbox((0, 0), ln, font=font, stroke_width=8)[3] for ln in lines) + 20 * (len(lines) - 1)
    y_cursor = 720 - total_h - 65

    for idx, ln in enumerate(lines):
        bbox = draw.textbbox((0, 0), ln, font=font, stroke_width=8)
        tw = bbox[2] - bbox[0]
        x = (1280 - tw) // 2
        color = "#FFD400" if idx == 0 else "#FFFFFF"
        draw.text((x, y_cursor), ln, font=font, fill=color, stroke_width=8, stroke_fill="#000000")
        y_cursor += (bbox[3] - bbox[1]) + 20

    img.save(dest, "JPEG", quality=95)


def render_video(script: dict, fmt: str, fallback_topic: str) -> tuple[Path, Path | None]:
    is_short = fmt == "short"
    w, h = (1080, 1920) if is_short else (1920, 1080)
    clips = []
    valid_images = []
    used_urls = set()

    scenes = script.get("scenes", [])
    if not scenes:
        raise RuntimeError("AI ssenariyda sahnalar (scenes) qaytarmadi.")

    for i, scene in enumerate(scenes):
        if isinstance(scene, str):
            narration = scene.strip()
            query = fallback_topic
        else:
            narration = str(scene.get("narration") or scene.get("text") or scene.get("voiceover") or "").strip()
            query = str(
                scene.get("image_query")
                or scene.get("visual_query")
                or scene.get("image")
                or scene.get("visual")
                or scene.get("query")
                or fallback_topic
            ).strip()

        if not narration:
            continue

        mp3 = OUT / f"{fmt}_{i}.mp3"
        vtt = OUT / f"{fmt}_{i}.vtt"
        ass = OUT / f"{fmt}_{i}.ass"
        img = OUT / f"{fmt}_{i}.jpg"
        clip = OUT / f"{fmt}_{i}.mp4"

        make_tts(narration, mp3, vtt)
        dur = max(audio_duration(mp3), 2.0)
        frames = int(dur * 30) + 1
        make_scene_ass(narration, dur, ass, is_short=is_short)

        got_img = (
            download_history_image(query, img, w, h, used_urls)
            or download_history_image(f"{query} painting", img, w, h, used_urls)
            or download_history_image(fallback_topic, img, w, h, used_urls)
            or download_history_image("ancient history painting", img, w, h, used_urls)
        )
        if got_img and img.exists():
            valid_images.append(img)
        elif valid_images and valid_images[i % len(valid_images)].exists():
            img = valid_images[i % len(valid_images)]
        else:
            make_gradient_fallback(img, w, h)
            valid_images.append(img)

        if i % 2 == 0:
            zp = f"zoompan=z='min(zoom+0.0007,1.12)':d={frames}:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s={w}x{h}:fps=30"
        else:
            zp = f"zoompan=z='if(lte(zoom,1.0),1.12,max(1.0,zoom-0.0007))':d={frames}:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s={w}x{h}:fps=30"

        ass_escaped = str(ass).replace("\\", "/").replace(":", "\\:")
        vf = f"scale={w}:{h}:flags=lanczos,setsar=1,{zp},ass='{ass_escaped}',format=yuv420p"

        subprocess.run([
            "ffmpeg", "-y", "-loop", "1", "-framerate", "30", "-i", str(img), "-i", str(mp3),
            "-vf", vf,
            "-c:v", "libx264", "-preset", "fast", "-crf", "18", "-pix_fmt", "yuv420p", "-r", "30",
            "-video_track_timescale", "15360",
            "-c:a", "aac", "-ar", "44100", "-ac", "2", "-b:a", "192k",
            "-shortest", "-t", f"{dur:.2f}", str(clip)
        ], check=True)
        clips.append(clip)

    if not clips:
        raise RuntimeError("Hech qanday video klip yasalmagan.")

    concat_txt = OUT / f"{fmt}_concat.txt"
    concat_txt.write_text("\n".join(f"file '{c.resolve()}'" for c in clips))
    raw_out = OUT / f"{fmt}_raw.mp4"
    subprocess.run([
        "ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat_txt),
        "-c:v", "libx264", "-preset", "fast", "-crf", "18", "-pix_fmt", "yuv420p", "-r", "30",
        "-c:a", "aac", "-ar", "44100", "-ac", "2", "-b:a", "192k",
        str(raw_out)
    ], check=True)

    final_out = OUT / f"{fmt}_final.mp4"
    music = Path("assets/music.mp3")
    if music.exists():
        subprocess.run([
            "ffmpeg", "-y", "-i", str(raw_out), "-stream_loop", "-1", "-i", str(music),
            "-filter_complex", "[1:a]volume=0.11[m];[0:a][m]amix=inputs=2:duration=first[a]",
            "-map", "0:v", "-map", "[a]",
            "-c:v", "copy", "-c:a", "aac", "-ar", "44100", "-ac", "2", "-b:a", "192k",
            str(final_out)
        ], check=True)
    else:
        raw_out.rename(final_out)

    thumb_out = None
    if not is_short and valid_images and valid_images[0].exists():
        thumb_out = OUT / "thumbnail.jpg"
        create_thumbnail(valid_images[0], script.get("thumbnail_text", fallback_topic[:24]), thumb_out)

    return final_out, thumb_out


def get_youtube_client():
    creds = Credentials(
        token=None,
        refresh_token=os.environ["YOUTUBE_REFRESH_TOKEN"],
        token_uri="https://oauth2.googleapis.com/token",
        client_id=os.environ["YOUTUBE_CLIENT_ID"],
        client_secret=os.environ["YOUTUBE_CLIENT_SECRET"],
        scopes=["https://www.googleapis.com/auth/youtube.upload"],
    )
    return build("youtube", "v3", credentials=creds)


def upload_youtube(video_path: Path, title: str, description: str, tags: list, thumb_path: Path | None = None) -> str:
    yt = get_youtube_client()
    body = {
        "snippet": {
            "title": title[:95],
            "description": description,
            "tags": tags[:15],
            "categoryId": "27",
            "defaultLanguage": "en",
        },
        "status": {
            "privacyStatus": "unlisted",  # Yoqsa keyin "public" qiling
            "selfDeclaredMadeForKids": False,
        },
    }
    media = MediaFileUpload(str(video_path), chunksize=1024 * 1024, resumable=True)
    req = yt.videos().insert(part="snippet,status", body=body, media_body=media)
    resp = None
    while resp is None:
        _, resp = req.next_chunk()
    vid_id = resp["id"]
    print(f"Yuklandi: https://youtu.be/{vid_id}")

    if thumb_path and thumb_path.exists():
        try:
            yt.thumbnails().set(
                videoId=vid_id,
                media_body=MediaFileUpload(str(thumb_path), mimetype="image/jpeg")
            ).execute()
            print("Muqova (thumbnail) qo‘yildi!")
        except Exception as e:
            print(f"Thumbnail xatosi: {e}")
    return vid_id


def main():
    topics = json.loads(Path("topics.json").read_text())
    target = next((t for t in topics if t["status"] == "pending"), None)
    if not target:
        print("Barcha mavzular tugadi.")
        return

    long_url = None
    for fmt in ("long", "short"):
        script = generate_script(target["topic"], fmt)
        title = f"{script['title']} #shorts" if fmt == "short" else script["title"]
        desc = script["description"]
        if fmt == "short" and long_url:
            desc = f"Full documentary: {long_url}\n\n{desc}"

        video, thumb = render_video(script, fmt, target["topic"])
        vid_id = upload_youtube(video, title, desc, script.get("tags", []), thumb_path=thumb)
        if fmt == "long":
            long_url = f"https://youtu.be/{vid_id}"

    target["status"] = "done"
    Path("topics.json").write_text(json.dumps(topics, indent=2))


if __name__ == "__main__":
    main()
