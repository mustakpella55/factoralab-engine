import asyncio
import json
import os
import re
import subprocess
from pathlib import Path

import edge_tts
import requests
from google import genai
from PIL import Image, ImageDraw, ImageFont

OUTPUT_DIR = Path("output")
ASSETS_DIR = Path("assets")
SCENES_DIR = ASSETS_DIR / "scenes"
OUTPUT_DIR.mkdir(exist_ok=True)
ASSETS_DIR.mkdir(exist_ok=True)
SCENES_DIR.mkdir(exist_ok=True)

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
- Provide 4 distinct visual scene queries ("scene_queries") that follow the story from start to finish. Each query must be 2-4 clean English keywords suitable for Pixabay photo search (e.g., "deep ocean bioluminescence", "ancient stone temple", "human brain neural network", "earth from orbit").
- Break the Turkish subtitles ("tr_lines") into 8 to 12 short, natural, punchy lines (each around 2-5 words, max ~35 characters) that match the spoken story smoothly.

Return ONLY valid JSON with this exact structure:
{{
  "series": "series name",
  "title_en": "short catchy title",
  "title_tr": "kısa çarpıcı Türkçe başlık",
  "scene_queries": [
    "scene 1 keywords",
    "scene 2 keywords",
    "scene 3 keywords",
    "scene 4 keywords"
  ],
  "en_narration": "Full spoken English script...",
  "tr_lines": [
    "Kısa Türkçe satır 1",
    "Kısa Türkçe satır 2"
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
    data = json.loads(match.group(0))

    queries = data.get("scene_queries") or []
    queries = [q.strip() for q in queries if isinstance(q, str) and q.strip()]
    fallback_queries = ["science laboratory light", "nature landscape dramatic", "abstract cosmos glow", "modern architecture night"]
    while len(queries) < 4:
        queries.append(fallback_queries[len(queries) % len(fallback_queries)])
    data["scene_queries"] = queries[:4]

    lines = data.get("tr_lines") or []
    lines = [re.sub(r"\s+", " ", str(x)).strip() for x in lines if str(x).strip()]
    if not lines:
        lines = [data.get("title_tr", "FactoraLab")]
    data["tr_lines"] = lines
    return data


async def make_voice_and_srt(en_text: str, tr_lines: list[str], mp3_path: Path, srt_path: Path) -> float:
    communicate = edge_tts.Communicate(text=en_text, voice="en-US-GuyNeural", rate="+5%")
    word_events = []

    stream = communicate.stream()
    mp3_bytes = bytearray()
    async for chunk in stream:
        chunk_type = chunk.get("type")
        if chunk_type == "audio":
            mp3_bytes.extend(chunk["data"])
        elif chunk_type == "WordBoundary":
            word_events.append((chunk["offset"] / 10_000_000.0, chunk["text"]))

    if mp3_bytes:
        mp3_path.write_bytes(bytes(mp3_bytes))
    else:
        await edge_tts.Communicate(text=en_text, voice="en-US-GuyNeural", rate="+5%").save(str(mp3_path))

    total_duration = (word_events[-1][0] + 0.7) if word_events else max(25.0, len(en_text.split()) * 0.42)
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
        srt_chunks.append(f"{idx + 1}\n{fmt_srt_time(start_t)} --> {fmt_srt_time(end_t)}\n{line}\n")

    srt_path.write_text("\n".join(srt_chunks), encoding="utf-8")
    return total_duration


def build_fallback_card(label: str, out_img: Path) -> Path:
    card = Image.new("RGB", (1080, 1920), (12, 18, 32))
    draw = ImageDraw.Draw(card)
    draw.rectangle([64, 240, 1016, 1680], outline=(56, 189, 248), width=3)
    try:
        font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 44)
    except Exception:
        font = ImageFont.load_default()
    draw.text((110, 320), "FACTORALAB", fill=(56, 189, 248), font=font)
    draw.text((110, 420), label[:42], fill=(241, 245, 249), font=font)
    card.save(out_img, quality=92)
    return out_img


def prepare_scene_image(pixabay_key: str, query: str, fallback_label: str, idx: int) -> Path:
    out_img = SCENES_DIR / f"scene_{idx}.jpg"
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) FactoraLab/1.0"}

    cleaned = re.sub(r"[^a-zA-Z0-9\s]", " ", query).strip()
    words = [w for w in cleaned.split() if len(w) > 2]
    queries_to_try = []
    if words:
        queries_to_try.append(" ".join(words[:3]))
        queries_to_try.append(" ".join(words[:2]))
        queries_to_try.append(words[0])
    queries_to_try.extend(["space stars", "science abstract", "technology light"])

    if pixabay_key:
        for q in queries_to_try:
            try:
                resp = requests.get(
                    "https://pixabay.com/api/",
                    params={
                        "key": pixabay_key,
                        "q": q,
                        "image_type": "photo",
                        "safesearch": "true",
                        "per_page": 10,
                    },
                    headers=headers,
                    timeout=15,
                )
                resp.raise_for_status()
                hits = resp.json().get("hits", [])
                if not hits:
                    print(f"[INFO] Sahne {idx + 1} ('{q}') için Pixabay sonucu boş.")
                    continue

                hit = hits[idx % len(hits)]
                img_url = hit.get("largeImageURL") or hit.get("webformatURL")
                if not img_url:
                    continue

                raw_path = SCENES_DIR / f"raw_{idx}.jpg"
                img_resp = requests.get(img_url, headers=headers, timeout=20)
                img_resp.raise_for_status()
                raw_path.write_bytes(img_resp.content)

                img = Image.open(raw_path).convert("RGB")
                target_w, target_h = 1280, 2276
                scale = min(target_w / img.width, target_h / img.height)
                fitted = img.resize((max(1, int(img.width * scale)), max(1, int(img.height * scale))))

                canvas = Image.new("RGB", (target_w, target_h), (10, 14, 24))
                paste_x = (target_w - fitted.width) // 2
                paste_y = (target_h - fitted.height) // 2
                canvas.paste(fitted, (paste_x, paste_y))

                overlay = Image.new("RGBA", (target_w, target_h), (8, 12, 22, 85))
                composed = Image.alpha_composite(canvas.convert("RGBA"), overlay).convert("RGB")
                composed.save(out_img, quality=92)
                print(f"[OK] Sahne {idx + 1} görseli hazırlandı ('{q}').")
                return out_img
            except Exception as exc:
                print(f"[WARN] Sahne {idx + 1} ('{q}') görseli alınamadı: {exc}")

    return build_fallback_card(fallback_label, out_img)


def render_video(scene_imgs: list[Path], mp3_path: Path, srt_path: Path, duration: float, out_mp4: Path) -> None:
    num_scenes = max(1, len(scene_imgs))
    scene_dur = duration / num_scenes
    srt_escaped = str(srt_path).replace("\\", "/").replace(":", "\\:")

    clip_paths = []
    for i, img_path in enumerate(scene_imgs):
        seg_dur = scene_dur if i < num_scenes - 1 else max(0.5, duration - scene_dur * (num_scenes - 1))
        seg_mp4 = SCENES_DIR / f"seg_{i}.mp4"
        dx = 60 if i % 2 == 0 else -60
        dy = 90 if i < 2 else -90
        vf_seg = (
            f"scale=1280:2276,"
            f"crop=1080:1920:x='(iw-ow)/2+{dx}*(t/{max(0.1, seg_dur):.2f}-0.5)':y='(ih-oh)/2+{dy}*(t/{max(0.1, seg_dur):.2f}-0.5)',"
            f"fps=30,format=yuv420p"
        )
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-loop",
                "1",
                "-i",
                str(img_path),
                "-vf",
                vf_seg,
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-t",
                f"{seg_dur:.2f}",
                str(seg_mp4),
            ],
            check=True,
        )
        clip_paths.append(seg_mp4)

    concat_list = SCENES_DIR / "concat.txt"
    concat_list.write_text(
        "\n".join(f"file '{p.resolve().as_posix()}'" for p in clip_paths) + "\n",
        encoding="utf-8",
    )

    merged_video = SCENES_DIR / "merged_silent.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(concat_list),
            "-c:v",
            "copy",
            str(merged_video),
        ],
        check=True,
    )

    style = (
        "PlayResX=1080,PlayResY=1920,"
        "FontName=DejaVu Sans,FontSize=52,Bold=1,"
        "PrimaryColour=&H00FFFFFF,OutlineColour=&H00000000,BackColour=&H99000000,"
        "BorderStyle=3,Outline=2,Shadow=0,Alignment=2,MarginL=72,MarginR=72,MarginV=230"
    )
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-i",
            str(merged_video),
            "-i",
            str(mp3_path),
            "-vf",
            f"subtitles='{srt_escaped}':force_style='{style}'",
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
        ],
        check=True,
    )


async def main() -> None:
    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()
    pixabay_key = os.environ.get("PIXABAY_API_KEY", "").strip()
    if not gemini_key:
        raise RuntimeError("GEMINI_API_KEY ortam değişkeni bulunamadı.")

    script = generate_script(gemini_key)
    print("Üretilen konu:", script.get("title_en"), "|", script.get("title_tr"))
    print("Sahne sorguları:", script.get("scene_queries"))

    mp3_path = OUTPUT_DIR / "narration.mp3"
    srt_path = OUTPUT_DIR / "subtitles.srt"
    out_mp4 = OUTPUT_DIR / "factoralab_latest.mp4"

    duration = await make_voice_and_srt(
        script["en_narration"],
        script["tr_lines"],
        mp3_path,
        srt_path,
    )

    scene_imgs = [
        prepare_scene_image(pixabay_key, q, script.get("title_tr", "FactoraLab"), idx)
        for idx, q in enumerate(script["scene_queries"])
    ]
    if scene_imgs:
        (OUTPUT_DIR / "background.jpg").write_bytes(scene_imgs[0].read_bytes())

    render_video(scene_imgs, mp3_path, srt_path, duration, out_mp4)

    meta_path = OUTPUT_DIR / "latest_meta.json"
    meta_path.write_text(json.dumps(script, ensure_ascii=False, indent=2), encoding="utf-8")
    print("Video hazır:", out_mp4)


if __name__ == "__main__":
    asyncio.run(main())
