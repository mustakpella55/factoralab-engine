import asyncio
import json
import os
import re
import subprocess
from pathlib import Path

import edge_tts
import requests
from google import genai
from PIL import Image, ImageDraw

OUTPUT_DIR = Path("output")
ASSETS_DIR = Path("assets")
OUTPUT_DIR.mkdir(exist_ok=True)
ASSETS_DIR.mkdir(exist_ok=True)

SERIES_LIST = [
    "60-Second Hidden Fact (surprising science, history, or everyday truth)",
    "What If? (intriguing thought experiment with a vivid payoff)",
    "Behind the Numbers (mind-bending statistics or real-world scale)",
    "Mind Tricks (psychology and how the human brain reacts)",
]


def generate_script(gemini_key: str) -> dict:
    client = genai.Client(api_key=gemini_key)
    prompt = f"""
You are the creative director of FactoraLab (@factora2lab), a high-retention short-form video channel.
Pick one engaging topic from these series:
{json.dumps(SERIES_LIST, indent=2)}

Rules:
- Never talk about software setup, coding, or tutorials.
- Make the English narration punchy, vivid, and around 75-95 words (~35-45 seconds spoken).
- Break the Turkish subtitles into 6 to 10 short, natural, easy-to-read lines matching the story flow.
- Provide a clean Pixabay search query (2-4 English keywords, e.g. "deep ocean glowing", "space nebula stars", "ancient ruins sunset") for visuals.

Return ONLY valid JSON with this exact structure:
{{
  "series": "series name",
  "title_en": "short catchy title",
  "title_tr": "kısa çarpıcı Türkçe başlık",
  "pixabay_query": "2-4 english keywords",
  "en_narration": "Full spoken English script...",
  "tr_lines": [
    "Türkçe altyazı satırı 1",
    "Türkçe altyazı satırı 2"
  ]
}}
"""
    response = client.models.generate_content(
        model="gemini-3.5-flash-lite",
        contents=prompt,
    )
    raw = response.text.strip()
    match = re.search(r"\{.*\}", raw, re.DOTALL)
    if not match:
        raise ValueError(f"Gemini JSON çıktısı ayrıştırılamadı: {raw[:300]}")
    return json.loads(match.group(0))


async def make_voice_and_srt(en_text: str, tr_lines: list[str], mp3_path: Path, srt_path: Path) -> float:
    communicate = edge_tts.Communicate(text=en_text, voice="en-US-GuyNeural", rate="+5%")
    word_events = []
    await communicate.save(str(mp3_path))

    stream = edge_tts.Communicate(text=en_text, voice="en-US-GuyNeural", rate="+5%").stream()
    async for chunk in stream:
        if chunk["type"] == "WordBoundary":
            word_events.append((chunk["offset"] / 10_000_000.0, chunk["text"]))

    total_duration = (word_events[-1][0] + 0.6) if word_events else max(25.0, len(en_text.split()) * 0.42)
    seg_dur = total_duration / max(1, len(tr_lines))

    def fmt_srt_time(sec: float) -> str:
        ms = int(max(0, sec) * 1000)
        h = ms // 3_600_000
        m = (ms % 3_600_000) // 60_000
        s = (ms % 60_000) // 1000
        rem = ms % 1000
        return f"{h:02d}:{m:02d}:{s:02d},{rem:03d}"

    srt_chunks = []
    for idx, line in enumerate(tr_lines):
        start_t = idx * seg_dur
        end_t = min(total_duration, (idx + 1) * seg_dur)
        clean_line = line.replace("\n", " ").strip()
        srt_chunks.append(f"{idx + 1}\n{fmt_srt_time(start_t)} --> {fmt_srt_time(end_t)}\n{clean_line}\n")

    srt_path.write_text("\n".join(srt_chunks), encoding="utf-8")
    return total_duration


def fetch_visual_or_card(pixabay_key: str, query: str, title_tr: str, out_img: Path) -> Path:
    if pixabay_key:
        try:
            resp = requests.get(
                "https://pixabay.com/api/",
                params={
                    "key": pixabay_key,
                    "q": query,
                    "image_type": "photo",
                    "min_width": 800,
                    "safesearch": "true",
                    "per_page": 5,
                },
                timeout=15,
            )
            resp.raise_for_status()
            hits = resp.json().get("hits", [])
            if hits:
                img_url = hits[0].get("largeImageURL") or hits[0].get("webformatURL")
                if img_url:
                    raw_path = ASSETS_DIR / "raw_bg.jpg"
                    img_bytes = requests.get(img_url, timeout=20).content
                    raw_path.write_bytes(img_bytes)

                    img = Image.open(raw_path).convert("RGB")
                    scale = max(1080 / img.width, 1920 / img.height)
                    resized = img.resize((int(img.width * scale), int(img.height * scale)))
                    left = (resized.width - 1080) // 2
                    top = (resized.height - 1920) // 2
                    cropped = resized.crop((left, top, left + 1080, top + 1920))

                    overlay = Image.new("RGBA", (1080, 1920), (10, 14, 24, 125))
                    composed = Image.alpha_composite(cropped.convert("RGBA"), overlay).convert("RGB")
                    composed.save(out_img, quality=92)
                    return out_img
        except Exception as exc:
            print(f"[WARN] Pixabay görseli alınamadı, yedek kart üretiliyor: {exc}")

    card = Image.new("RGB", (1080, 1920), (15, 23, 42))
    draw = ImageDraw.Draw(card)
    draw.rectangle([70, 220, 1010, 1700], outline=(56, 189, 248), width=4)
    draw.text((120, 300), "FACTORALAB", fill=(56, 189, 248))
    draw.text((120, 420), title_tr[:60], fill=(248, 250, 252))
    card.save(out_img, quality=92)
    return out_img


def render_video(img_path: Path, mp3_path: Path, srt_path: Path, duration: float, out_mp4: Path) -> None:
    srt_escaped = str(srt_path).replace("\\", "/").replace(":", "\\:")
    vf_filter = (
        "scale=1200:2134:force_original_aspect_ratio=increase,"
        "crop=1080:1920:x='(iw-ow)/2+30*sin(t*0.5)':y='(ih-oh)/2+50*cos(t*0.4)',"
        "eq=contrast=1.08:brightness=-0.04:saturation=1.12,"
        "fps=30,"
        f"subtitles='{srt_escaped}':force_style='FontName=Arial,FontSize=11,PrimaryColour=&H00FFFFFF,BackColour=&H80000000,OutlineColour=&H00000000,BorderStyle=3,Outline=1,Shadow=1,Alignment=2,MarginL=70,MarginR=70,MarginV=190'"
    )
    cmd = [
        "ffmpeg",
        "-y",
        "-loop",
        "1",
        "-i",
        str(img_path),
        "-i",
        str(mp3_path),
        "-vf",
        vf_filter,
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-b:a",
        "192k",
        "-t",
        f"{duration:.2f}",
        str(out_mp4),
    ]
    subprocess.run(cmd, check=True)


async def main() -> None:
    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()
    pixabay_key = os.environ.get("PIXABAY_API_KEY", "").strip()
    if not gemini_key:
        raise RuntimeError("GEMINI_API_KEY ortam değişkeni bulunamadı.")

    script = generate_script(gemini_key)
    print("Üretilen konu:", script.get("title_en"), "|", script.get("title_tr"))

    mp3_path = OUTPUT_DIR / "narration.mp3"
    srt_path = OUTPUT_DIR / "subtitles.srt"
    bg_img = OUTPUT_DIR / "background.jpg"
    out_mp4 = OUTPUT_DIR / "factoralab_latest.mp4"

    duration = await make_voice_and_srt(
        script["en_narration"],
        script["tr_lines"],
        mp3_path,
        srt_path,
    )
    fetch_visual_or_card(pixabay_key, script.get("pixabay_query", "science space"), script.get("title_tr", "FactoraLab"), bg_img)
    render_video(bg_img, mp3_path, srt_path, duration, out_mp4)

    meta_path = OUTPUT_DIR / "latest_meta.json"
    meta_path.write_text(json.dumps(script, ensure_ascii=False, indent=2), encoding="utf-8")
    print("Video hazır:", out_mp4)


if __name__ == "__main__":
    asyncio.run(main())
