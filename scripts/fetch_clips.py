"""
fetch_clips.py
يجلب مقطعًا واحدًا لزوجين متناسقين من Pexels ثم يعيد استخدامه
في كل مشاهد الحلقة، حتى لا تتغير الشخصيات بين المشاهد.
"""

import json
import os
import shutil
import sys

import requests

PEXELS_API_KEY = os.environ.get("PEXELS_API_KEY")
SEARCH_URL = "https://api.pexels.com/videos/search"

# نبحث عن زوجين في لقطة واحدة ثم نستخدم نفس الفيديو في كل المشاهد.
# ده لا يضمن شخصيات بعينها من Pexels، لكنه يضمن أن كل مشاهد الحلقة
# تستخدم نفس الأشخاص فعليًا بدل اختيار أشخاص مختلفين لكل مشهد.
CHARACTER_QUERIES = [
    "young Arab Middle Eastern couple front view faces visible romantic",
    "young Middle Eastern man woman talking face visible romantic",
    "young Arab couple close up faces visible cinematic"
]

IRRELEVANT_VISUAL_TERMS = {
    "camera", "cameras", "photography", "space shuttle", "spaceship",
    "teamwork", "team work", "office", "business meeting", "street",
    "city street", "road", "highway", "mountain road", "road trip",
}


def topic_visual_anchor(topic: str) -> str:
    """Return a topic-specific English anchor for stock footage searches."""
    normalized = str(topic or "").lower()
    if any(term in normalized for term in ("التلفزيون", "تلفزيون", "الشاشة الذكية", "التلفاز")):
        return "smart television smart TV streaming screen living room remote control"
    if any(term in normalized for term in ("خصوصية", "بيانات المشاهدة", "جمع بيانات", "تجسس")):
        return "digital privacy data collection smart devices computer screen"
    if any(term in normalized for term in ("كلمة المرور", "كلمات المرور", "مفاتيح المرور", "الحساب", "اختراق", "سرقة رقم")):
        return "cybersecurity account protection smartphone authentication password"
    if any(term in normalized for term in ("الهاتف", "الموبايل", "الموبايل", "الموبايل", "الموبايل", "موبايل", "الموبايل", "الموبايل")):
        return "smartphone mobile phone apps digital technology"
    if any(term in normalized for term in ("الذكاء الاصطناعي", "ذكاء اصطناعي", "روبوت", "شات جي بي تي")):
        return "artificial intelligence computer technology digital interface"
    if any(term in normalized for term in ("الإنترنت", "الانترنت", "الواي فاي", "الراوتر", "dns")):
        return "internet network router wifi computer technology"
    if any(term in normalized for term in ("نملة", "النمل", "النحلة", "النحل")):
        return "ants insects colony"
    if any(term in normalized for term in ("بطارية", "الكهرباء", "المغناطيس")):
        return "battery electricity science"
    if any(term in normalized for term in ("القمر", "النجوم", "الفضاء", "الكواكب")):
        return "space astronomy science"
    if any(term in normalized for term in ("الغيوم", "المطر", "البرق", "الرعد")):
        return "weather nature science"
    if any(term in normalized for term in ("النبات", "الأشجار", "الزهور")):
        return "plants nature science"
    return "digital technology devices screens computers cybersecurity"

def is_story(script: dict) -> bool:
    return script.get("content_type") == "story" or str(script.get("topic", "")).strip().startswith("سلسلة:")

def scene_query(scene: dict, topic: str = "") -> str:
    keywords = scene.get("keywords", "")
    if isinstance(keywords, list):
        keywords = " ".join(str(x) for x in keywords)
    words = str(keywords).strip().lower()
    for term in IRRELEVANT_VISUAL_TERMS:
        words = words.replace(term, " ")
    words = " ".join(words.split())
    anchor = topic_visual_anchor(topic)
    return f"{anchor} {words}".strip()

def find_best_video_file(video: dict) -> str | None:
    files = sorted(
        [f for f in video.get("video_files", []) if f.get("width") and f["width"] >= 1280],
        key=lambda f: f["width"],
    )
    if files:
        return files[0]["link"]
    files = video.get("video_files", [])
    return files[0]["link"] if files else None


def search_clip(query: str) -> str | None:
    headers = {"Authorization": PEXELS_API_KEY}
    params = {
        "query": query,
        "orientation": "landscape",
        "size": "medium",
        "per_page": 10,
    }
    resp = requests.get(SEARCH_URL, headers=headers, params=params, timeout=30)
    resp.raise_for_status()
    videos = resp.json().get("videos", [])
    if not videos:
        return None
    ranked = sorted(
        videos,
        key=lambda v: (
            int(v.get("duration", 0) or 0),
            max([int(f.get("width", 0) or 0) for f in v.get("video_files", [])] or [0]),
        ),
        reverse=True,
    )
    return find_best_video_file(ranked[0])


def download(url: str, out_path: str):
    with requests.get(url, stream=True, timeout=60) as r:
        r.raise_for_status()
        with open(out_path, "wb") as f:
            for chunk in r.iter_content(chunk_size=1024 * 1024):
                f.write(chunk)


def main():
    if not PEXELS_API_KEY:
        print("خطأ: PEXELS_API_KEY غير موجود", file=sys.stderr)
        sys.exit(1)

    with open("script.json", "r", encoding="utf-8") as f:
        script = json.load(f)

    os.makedirs("clips", exist_ok=True)

    if is_story(script):
        base_clip = "clips/character_base.mp4"
        print("نوع المحتوى: قصة — تثبيت نفس الشخصيات في كل المشاهد...")
        url = None
        for query in CHARACTER_QUERIES:
            print(f"بحث Pexels: {query}")
            url = search_clip(query)
            if url:
                break
        if not url:
            url = search_clip("young couple romantic") or search_clip("romantic couple")
        if not url:
            print("خطأ: تعذر إيجاد فيديو أساسي للشخصيات", file=sys.stderr)
            sys.exit(1)

        download(url, base_clip)
        for i, _scene in enumerate(script["scenes"]):
            shutil.copyfile(base_clip, f"clips/scene_{i}.mp4")
            print(f"تم تثبيت نفس الشخصيات في المشهد {i + 1}")
    else:
        print("نوع المحتوى: معلوماتي — كل مشهد سيأخذ لقطة مناسبة لموضوعه.")
        for i, scene in enumerate(script["scenes"]):
            query = scene_query(scene, script.get("topic", ""))
            print(f"بحث Pexels للمشهد {i + 1}: {query}")
            url = search_clip(query)
            if not url:
                # Keep fallback footage within the approved digital/technology direction.
                url = search_clip(topic_visual_anchor(script.get("topic", ""))) or search_clip(
                    "digital technology devices screens cybersecurity"
                )
            if not url:
                print(f"خطأ: تعذر إيجاد مقطع للمشهد {i + 1}", file=sys.stderr)
                sys.exit(1)
            download(url, f"clips/scene_{i}.mp4")
            print(f"تم تحميل مقطع المشهد {i + 1}")

if __name__ == "__main__":
    main()
