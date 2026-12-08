import asyncio
import json
import math
import os
import re
import subprocess
from pathlib import Path

import edge_tts
from google import genai
from PIL import Image, ImageDraw, ImageFont

OUTPUT_DIR = Path("output")
ASSETS_DIR = Path("assets")
SCENES_DIR = ASSETS_DIR / "scenes"
OUTPUT_DIR.mkdir(exist_ok=True)
ASSETS_DIR.mkdir(exist_ok=True)
SCENES_DIR.mkdir(exist_ok=True)

WIDTH = 1080
HEIGHT = 1920
SCENE_W = 1280
SCENE_H = 2276

JOKE_STYLES = [
    "Klasik esnaf / mahalle fıkrası (sıcak, samimi, sürpriz final)",
    "Absürt günlük hayat fıkrası (beklenmedik mantık tersköşesi)",
    "Bilim, teknoloji veya tarih temalı mizahi fıkra",
    "Akıllı cevap / hazırcevaplık fıkrası",
]


def load_font(size: int, bold: bool = True) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
        if bold
        else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "C:/Windows/Fonts/arialbd.ttf" if bold else "C:/Windows/Fonts/arial.ttf",
    ]
    for path in candidates:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size=size)
            except Exception:
                pass
    return ImageFont.load_default()


def generate_joke_script(gemini_key: str) -> dict:
    client = genai.Client(api_key=gemini_key)
    prompt = f"""
Sen mizah anlayışı güçlü, kısa dikey (9:16) videolar için Türkçe fıkra senaryoları yazan bir yönetmensin.
Aşağıdaki tarzlardan birini seçip tamamen TÜRKÇE, akıcı, doğal ve sonunda güldüren bir fıkra yaz:
{json.dumps(JOKE_STYLES, ensure_ascii=False, indent=2)}

Kurallar:
- Tüm metinler (başlık, fıkra metni, sahne açıklamaları, altyazı satırları) %100 TÜRKÇE olsun.
- Fıkra anlatımı yaklaşık 28-40 saniye sürecek şekilde (~65-90 kelime) akıcı ve konuşma diline uygun olsun.
- Esprinin patladığı (punchline) kısımda ritmi yakalayacak kısa cümleler kullan.
- Fıkrayı 4 görsel sahneye ("scenes") böl. Her sahnede:
  * "mood": "curious" | "shocked" | "smug" | "laugh"
  * "setting": "cafe" | "street" | "office" | "space_lab"
  * "left_char_line": sol karakterin kısa tepki/replik baloncuğu (en fazla 4-5 kelime, boş olabilir)
  * "right_char_line": sağ karakterin kısa tepki/replik baloncuğu (en fazla 4-5 kelime, boş olabilir)
- "caption_lines": ekranda akacak kısa, vurgulu Türkçe altyazı satırları (8-12 satır, her satır en fazla 4-5 kelime).

Sadece geçerli JSON döndür:
{{
  "baslik": "Kısa Çarpıcı Fıkra Başlığı",
  "tarz": "Seçilen tarz",
  "fikra_metni": "Fıkranın tam Türkçe anlatım metni...",
  "scenes": [
    {{
      "mood": "curious",
      "setting": "cafe",
      "left_char_line": "Bak şu işe...",
      "right_char_line": ""
    }}
  ],
  "caption_lines": [
    "Kısa altyazı satırı 1",
    "Kısa altyazı satırı 2"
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

    scenes = data.get("scenes") or []
    defaults = [
        {"mood": "curious", "setting": "cafe", "left_char_line": "Hadi ya?", "right_char_line": "Dinle bak..."},
        {"mood": "smug", "setting": "street", "left_char_line": "Ben demiştim", "right_char_line": "Aga öyle değil"},
        {"mood": "shocked", "setting": "office", "left_char_line": "Nasıl yani?!", "right_char_line": "Ciddiyim!"},
        {"mood": "laugh", "setting": "cafe", "left_char_line": "İyiymiş bu!", "right_char_line": "Ahahaha!"},
    ]
    clean_scenes = []
    for i in range(4):
        base = defaults[i]
        item = scenes[i] if i < len(scenes) and isinstance(scenes[i], dict) else {}
        clean_scenes.append(
            {
                "mood": str(item.get("mood") or base["mood"]).strip().lower(),
                "setting": str(item.get("setting") or base["setting"]).strip().lower(),
                "left_char_line": str(item.get("left_char_line") or "").strip()[:28],
                "right_char_line": str(item.get("right_char_line") or "").strip()[:28],
            }
        )
    data["scenes"] = clean_scenes

    lines = data.get("caption_lines") or []
    lines = [re.sub(r"\s+", " ", str(x)).strip() for x in lines if str(x).strip()]
    if not lines:
        lines = [part.strip() for part in re.split(r"[.!?]+", data.get("fikra_metni", "")) if part.strip()]
    data["caption_lines"] = lines
    return data


def draw_character(
    draw: ImageDraw.ImageDraw,
    cx: int,
    cy: int,
    shirt_color: tuple[int, int, int],
    hair_color: tuple[int, int, int],
    mood: str,
    flip: bool = False,
) -> None:
    outline = (20, 24, 34)
    # Gövde
    draw.rounded_rectangle(
        [cx - 115, cy + 70, cx + 115, cy + 310],
        radius=48,
        fill=shirt_color,
        outline=outline,
        width=7,
    )
    # Boyun
    draw.rectangle([cx - 32, cy + 35, cx + 32, cy + 85], fill=(246, 198, 162), outline=outline, width=6)
    # Kafa
    draw.ellipse([cx - 95, cy - 115, cx + 95, cy + 65], fill=(250, 206, 170), outline=outline, width=7)
    # Saç
    draw.pieslice([cx - 98, cy - 135, cx + 98, cy - 20], start=180, end=360, fill=hair_color, outline=outline, width=7)

    dir_shift = -8 if flip else 8
    # Gözler
    for ex in (cx - 36 + dir_shift // 2, cx + 36 + dir_shift // 2):
        draw.ellipse([ex - 20, cy - 42, ex + 20, cy - 2], fill=(255, 255, 255), outline=outline, width=5)
        pupil_r = 12 if mood == "shocked" else 8
        draw.ellipse(
            [ex - pupil_r + dir_shift // 3, cy - 24 - pupil_r, ex + pupil_r + dir_shift // 3, cy - 24 + pupil_r],
            fill=outline,
        )

    # Kaşlar
    brow_y = cy - 62
    if mood == "shocked":
        draw.line([(cx - 56, brow_y - 12), (cx - 16, brow_y - 22)], fill=outline, width=7)
        draw.line([(cx + 16, brow_y - 22), (cx + 56, brow_y - 12)], fill=outline, width=7)
    elif mood == "smug":
        draw.line([(cx - 56, brow_y - 4), (cx - 16, brow_y - 10)], fill=outline, width=7)
        draw.line([(cx + 16, brow_y - 16), (cx + 56, brow_y - 4)], fill=outline, width=7)
    else:
        draw.line([(cx - 56, brow_y - 8), (cx - 16, brow_y - 12)], fill=outline, width=7)
        draw.line([(cx + 16, brow_y - 12), (cx + 56, brow_y - 8)], fill=outline, width=7)

    # Ağız
    if mood == "laugh":
        draw.pieslice([cx - 42, cy - 2, cx + 42, cy + 48], start=0, end=180, fill=(220, 55, 75), outline=outline, width=6)
    elif mood == "shocked":
        draw.ellipse([cx - 22, cy + 6, cx + 22, cy + 44], fill=(180, 45, 65), outline=outline, width=6)
    elif mood == "smug":
        draw.arc([cx - 35, cy + 8, cx + 35, cy + 36], start=10, end=170, fill=outline, width=6)
    else:
        draw.line([(cx - 26, cy + 24), (cx + 26, cy + 20)], fill=outline, width=6)


def draw_speech_bubble(
    draw: ImageDraw.ImageDraw,
    text: str,
    box: tuple[int, int, int, int],
    tail_x: int,
    tail_y: int,
    font: ImageFont.ImageFont,
) -> None:
    if not text:
        return
    x1, y1, x2, y2 = box
    outline = (24, 30, 44)
    draw.rounded_rectangle([x1, y1, x2, y2], radius=28, fill=(255, 252, 240), outline=outline, width=6)
    draw.polygon([(tail_x - 18, y2 - 2), (tail_x + 18, y2 - 2), (tail_x, tail_y)], fill=(255, 252, 240), outline=outline)
    draw.line([(tail_x - 16, y2 - 2), (tail_x + 16, y2 - 2)], fill=(255, 252, 240), width=7)

    bbox = draw.textbbox((0, 0), text, font=font)
    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]
    tx = x1 + max(14, (x2 - x1 - tw) // 2)
    ty = y1 + max(10, (y2 - y1 - th) // 2)
    draw.text((tx, ty), text, fill=(18, 24, 38), font=font)


def build_animated_scene_image(title: str, scene: dict, idx: int) -> Path:
    out_img = SCENES_DIR / f"scene_{idx}.jpg"
    setting = scene.get("setting", "cafe")
    mood = scene.get("mood", "curious")

    bg_palettes = {
        "cafe": ((36, 26, 24), (74, 48, 38), (245, 178, 82)),
        "street": ((20, 34, 54), (42, 74, 108), (94, 214, 196)),
        "office": ((24, 28, 46), (52, 62, 98), (129, 140, 248)),
        "space_lab": ((14, 18, 38), (34, 24, 68), (56, 189, 248)),
    }
    c_top, c_bot, accent = bg_palettes.get(setting, bg_palettes["cafe"])

    img = Image.new("RGB", (SCENE_W, SCENE_H), c_top)
    draw = ImageDraw.Draw(img)

    # Yumuşak dikey gradyan bantları
    steps = 16
    for s in range(steps):
        t = s / (steps - 1)
        r = int(c_top[0] * (1 - t) + c_bot[0] * t)
        g = int(c_top[1] * (1 - t) + c_bot[1] * t)
        b = int(c_top[2] * (1 - t) + c_bot[2] * t)
        y_start = int(s * SCENE_H / steps)
        y_end = int((s + 1) * SCENE_H / steps)
        draw.rectangle([0, y_start, SCENE_W, y_end], fill=(r, g, b))

    # Arka plan dekoratif geometrik çizgiler / yıldız noktaları
    for k in range(14):
        angle = k * 0.45 + idx
        px = int((SCENE_W * 0.5) + math.cos(angle) * (220 + (k % 4) * 95))
        py = int((SCENE_H * 0.42) + math.sin(angle * 1.3) * (260 + (k % 3) * 110))
        rad = 6 + (k % 3) * 5
        draw.ellipse([px - rad, py - rad, px + rad, py + rad], fill=accent)

    # Üst başlık rozeti
    title_font = load_font(42, bold=True)
    badge_font = load_font(28, bold=True)
    bubble_font = load_font(34, bold=True)

    draw.rounded_rectangle([90, 210, SCENE_W - 90, 350], radius=32, fill=(15, 20, 34), outline=accent, width=5)
    draw.text((130, 230), f"SAHNE {idx + 1} • FIKRA KÖŞESİ", fill=accent, font=badge_font)
    draw.text((130, 272), title[:34], fill=(248, 250, 252), font=title_font)

    # İki karakter
    left_y = 1120 + (25 if idx % 2 == 0 else -20)
    right_y = 1135 + (-25 if idx % 2 == 0 else 20)
    draw_character(draw, 390, left_y, (59, 130, 246), (45, 32, 24), mood, flip=False)
    draw_character(draw, 890, right_y, (245, 158, 11), (30, 30, 36), "laugh" if mood == "shocked" else mood, flip=True)

    # Konuşma balonları
    draw_speech_bubble(
        draw,
        scene.get("left_char_line", ""),
        (110, 740, 620, 860),
        370,
        920,
        bubble_font,
    )
    draw_speech_bubble(
        draw,
        scene.get("right_char_line", ""),
        (660, 620, 1170, 740),
        900,
        800,
        bubble_font,
    )

    img.save(out_img, quality=92)
    return out_img


async def make_turkish_voice_and_srt(tr_text: str, caption_lines: list[str], mp3_path: Path, srt_path: Path) -> float:
    communicate = edge_tts.Communicate(text=tr_text, voice="tr-TR-AhmetNeural", rate="+3%")
    word_events = []

    mp3_bytes = bytearray()
    async for chunk in communicate.stream():
        chunk_type = chunk.get("type")
        if chunk_type == "audio":
            mp3_bytes.extend(chunk["data"])
        elif chunk_type == "WordBoundary":
            word_events.append((chunk["offset"] / 10_000_000.0, chunk["text"]))

    if mp3_bytes:
        mp3_path.write_bytes(bytes(mp3_bytes))
    else:
        await edge_tts.Communicate(text=tr_text, voice="tr-TR-AhmetNeural", rate="+3%").save(str(mp3_path))

    total_duration = (word_events[-1][0] + 0.7) if word_events else max(22.0, len(tr_text.split()) * 0.45)
    seg_dur = total_duration / max(1, len(caption_lines))

    def fmt_srt_time(sec: float) -> str:
        ms = int(max(0, sec) * 1000)
        h = ms // 3_600_000
        m = (ms % 3_600_000) // 60_000
        s = (ms % 60_000) // 1000
        rem = ms % 1000
        return f"{h:02d}:{m:02d}:{s:02d},{rem:03d}"

    srt_chunks = []
    for idx, line in enumerate(caption_lines):
        start_t = idx * seg_dur
        end_t = min(total_duration, (idx + 1) * seg_dur)
        srt_chunks.append(f"{idx + 1}\n{fmt_srt_time(start_t)} --> {fmt_srt_time(end_t)}\n{line}\n")

    srt_path.write_text("\n".join(srt_chunks), encoding="utf-8")
    return total_duration


def render_animated_video(scene_imgs: list[Path], mp3_path: Path, srt_path: Path, duration: float, out_mp4: Path) -> None:
    num_scenes = max(1, len(scene_imgs))
    scene_dur = duration / num_scenes
    srt_escaped = str(srt_path).replace("\\", "/").replace(":", "\\:")

    clip_paths = []
    for i, img_path in enumerate(scene_imgs):
        seg_dur = scene_dur if i < num_scenes - 1 else max(0.5, duration - scene_dur * (num_scenes - 1))
        seg_mp4 = SCENES_DIR / f"seg_{i}.mp4"
        amp_x = 75 if i % 2 == 0 else -75
        amp_y = 95 if i < 2 else -95
        vf_seg = (
            f"scale={SCENE_W}:{SCENE_H},"
            f"crop={WIDTH}:{HEIGHT}:x='(iw-ow)/2+{amp_x}*sin(t*1.2)':y='(ih-oh)/2+{amp_y}*cos(t*1.0)',"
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
        "FontName=DejaVu Sans,FontSize=54,Bold=1,"
        "PrimaryColour=&H00FFFFFF,OutlineColour=&H00000000,BackColour=&HB0000000,"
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
    if not gemini_key:
        raise RuntimeError("GEMINI_API_KEY ortam değişkeni bulunamadı.")

    script = generate_joke_script(gemini_key)
    print("Üretilen fıkra:", script.get("baslik"), "| Tarz:", script.get("tarz"))

    mp3_path = OUTPUT_DIR / "narration.mp3"
    srt_path = OUTPUT_DIR / "subtitles.srt"
    out_mp4 = OUTPUT_DIR / "factoralab_latest.mp4"

    duration = await make_turkish_voice_and_srt(
        script["fikra_metni"],
        script["caption_lines"],
        mp3_path,
        srt_path,
    )

    scene_imgs = [
        build_animated_scene_image(script.get("baslik", "Fıkra Köşesi"), sc, idx)
        for idx, sc in enumerate(script["scenes"])
    ]
    if scene_imgs:
        (OUTPUT_DIR / "background.jpg").write_bytes(scene_imgs[0].read_bytes())

    render_animated_video(scene_imgs, mp3_path, srt_path, duration, out_mp4)

    meta_path = OUTPUT_DIR / "latest_meta.json"
    meta_path.write_text(json.dumps(script, ensure_ascii=False, indent=2), encoding="utf-8")
    print("Türkçe fıkra videosu hazır:", out_mp4)


if __name__ == "__main__":
    asyncio.run(main())
