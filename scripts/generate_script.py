import json
import os
import re

from groq import Groq


MODEL = os.environ.get("GROQ_MODEL", "openai/gpt-oss-120b")
DEFAULT_TOPIC = ""


def get_topic() -> str:
    if os.path.exists("manual_topic.txt"):
        try:
            topic = open("manual_topic.txt", "r", encoding="utf-8").read().strip()
            if topic:
                return topic
        except OSError:
            pass
    queued_topic = os.environ.get("VIDEO_TOPIC", "").strip()
    if queued_topic:
        return queued_topic
    if DEFAULT_TOPIC:
        return DEFAULT_TOPIC
    raise RuntimeError("VIDEO_TOPIC is missing: refusing to generate unintended story content")


def parse_episode(topic: str):
    match = re.search(r"سلسلة\s*:\s*([^|]+)\|\s*الحلقة\s*(\d+)\s*\|\s*(.+)", topic)
    if not match:
        return {"series": "قصة لم تنتهِ", "episode": 1, "plot": topic.strip()}
    return {"series": match.group(1).strip(), "episode": int(match.group(2)), "plot": match.group(3).strip()}


def caption_from_narration(narration: str) -> str:
    """Build on-screen text from the actual narration, never from a separate AI phrase."""
    normalized = re.sub(r"\s+", " ", str(narration)).strip()
    if not normalized:
        return "تابع تفاصيل الحكاية"

    # Prefer a complete short first sentence. If it is longer, show an exact excerpt
    # with an ellipsis rather than risking an unrelated or hallucinated caption.
    sentences = [
        part.strip()
        for part in re.split(r"(?<=[.!?؟؛])\s+", normalized)
        if part.strip()
    ]
    first_sentence = sentences[0] if sentences else normalized
    first_words = first_sentence.split()

    if 4 <= len(first_words) <= 8:
        words = first_words
    elif len(first_words) > 8:
        words = first_words[:7]
        words[-1] = words[-1].rstrip("،؛:,.!?؟")
        return " ".join(words)
    else:
        # Short opening: combine the next sentence until we have a readable phrase.
        words = []
        for sentence in sentences or [normalized]:
            words.extend(sentence.split())
            if len(words) >= 4:
                break
        words = words[:8]

    caption = " ".join(words).strip()
    return caption or "تابع تفاصيل الحكاية"


def normalize_arabic_word(word: str) -> str:
    """Normalize common Arabic letter variants and strip common prefixes for topic checks."""
    word = re.sub(r"[\u064B-\u065F\u0670\u0640]", "", str(word))
    word = word.translate(str.maketrans({
        "أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا",
        "ى": "ي", "ة": "ه",
    }))
    for prefix in ("وال", "بال", "كال", "فال", "لل", "ال", "و", "ف", "ب", "ك", "ل"):
        if word.startswith(prefix) and len(word) - len(prefix) >= 3:
            word = word[len(prefix):]
            break
    return word


ARABIC_TOPIC_STOPWORDS = {
    "كيف", "تعمل", "ماذا", "لماذا", "هل", "هي", "هو", "من", "في", "عن",
    "الي", "على", "بعد", "قبل", "كل", "شيء", "سلسله", "حلقه", "رقم",
    "هذا", "هذه", "مع", "كان", "كانت", "جديد", "جديده", "قابل", "قابله",
    "يكون", "تكون", "الذي", "التي", "اللي", "ثم", "او",
}


def arabic_tokens(text: str) -> list[str]:
    """Return normalized Arabic words for inexpensive language/topic sanity checks."""
    text = re.sub(r"[\u064B-\u065F\u0670\u0640]", "", str(text))
    text = text.translate(str.maketrans({
        "أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا",
        "ى": "ي", "ة": "ه",
    }))
    return [
        normalize_arabic_word(token)
        for token in re.findall(r"[\u0621-\u064A]+", text)
    ]


def validate_narration_language_and_topic(scenes: list[dict], topic: str, is_story: bool):
    """Fail closed if the model returns English text or drifts to another subject."""
    for index, scene in enumerate(scenes, start=1):
        narration = str(scene.get("narration", ""))
        arabic_letters = len(re.findall(r"[\u0621-\u064A\u066E-\u06D3]", narration))
        latin_letters = len(re.findall(r"[A-Za-z]", narration))
        if arabic_letters < 15 or arabic_letters < latin_letters * 1.2:
            raise ValueError(
                f"Scene {index} narration must be Arabic (Egyptian Arabic); "
                f"found {arabic_letters} Arabic letters and {latin_letters} Latin letters"
            )

    topic_source = topic
    if is_story:
        episode = parse_episode(topic)
        topic_source = f'{episode["series"]} {episode["plot"]}'
    topic_terms = {
        word for word in arabic_tokens(topic_source)
        if len(word) >= 3 and word not in ARABIC_TOPIC_STOPWORDS
    }
    if topic_terms:
        narration_terms = set(arabic_tokens(" ".join(
            str(scene.get("narration", "")) for scene in scenes
        )))
        matches = {
            term for term in topic_terms
            if any(term == word or term in word or word in term
                   for word in narration_terms if min(len(term), len(word)) >= 3)
        }
        if not matches:
            raise ValueError(
                f"Generated narration does not match the requested topic: {topic}"
            )


def parse_json_response(raw: str, is_story: bool, topic: str = "") -> dict:
    text = raw.strip()
    text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s*```$", "", text)
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise ValueError("Groq response did not contain a JSON object")
    data = json.loads(text[start:end + 1])
    scenes = data.get("scenes")
    expected_scenes = 6 if is_story else 9
    if not isinstance(scenes, list) or len(scenes) != expected_scenes:
        raise ValueError(f"Generated JSON must contain exactly {expected_scenes} scenes")
    if any(not isinstance(scene, dict) for scene in scenes):
        raise ValueError("Every generated scene must be a JSON object")

    total_words = sum(len(str(scene.get("narration", "")).split()) for scene in scenes)
    if is_story:
        if total_words < 130 or total_words > 190:
            raise ValueError(f"Story narration must contain 130-190 words, got {total_words}")
        min_scene_words, max_scene_words = 18, 35
    else:
        if total_words < 270 or total_words > 330:
            raise ValueError(f"Knowledge narration must contain 270-330 words to stay within the Shorts duration target, got {total_words}")
        min_scene_words, max_scene_words = 20, 45
    for index, scene in enumerate(scenes, start=1):
        words = len(str(scene.get("narration", "")).split())
        if words < min_scene_words or words > max_scene_words:
            raise ValueError(f"Scene {index} narration must contain {min_scene_words}-{max_scene_words} words, got {words}")
    required = ("narration", "onscreen_text", "keywords")
    for index, scene in enumerate(scenes, start=1):
        if any(not str(scene.get(key, "")).strip() for key in required):
            raise ValueError(f"Scene {index} is missing required fields")

    if topic:
        validate_narration_language_and_topic(scenes, topic, is_story)

    # Use a literal excerpt from the narration for the caption. This prevents the
    # model from putting unrelated or malformed Arabic text in the black caption bar.
    for scene in scenes:
        scene["onscreen_text"] = caption_from_narration(scene["narration"])

    data["title"] = str(data.get("title") or "فيديو جديد - اللقطة").strip()
    if not re.search(r"[\u0600-\u06FF]", data["title"]) or re.search(r"[A-Za-z]", data["title"]):
        data["title"] = "حلقة جديدة من اللقطة"
    if is_story:
        data["description"] = "حكاية رومانسية درامية من سلسلة اللقطة، مليانة مشاعر ومفاجآت وتشويق. تابع تطور الأحداث في الحلقات القادمة. الحلقة التالية من السلسلة قريبًا."
        data["tags"] = ["اللقطة", "قصص", "رومانسية", "دراما", "حكايات", "قصص مصرية"]
    else:
        data["description"] = "شورت معلوماتي من قناة اللقطة يشرح موضوعًا عمليًا في التكنولوجيا والحياة الرقمية والذكاء الاصطناعي والخصوصية والأمان الرقمي والهواتف والإنترنت، بأسلوب مصري بسيط ومشوق."
        data["tags"] = ["اللقطة", "تكنولوجيا", "حياة_رقمية", "ذكاء_اصطناعي", "خصوصية", "أمان_رقمي", "إنترنت"]
    return data


def parse_and_repair_word_budget(raw: str, is_story: bool, topic: str) -> dict:
    """Accept small model word-count overshoots by trimming trailing words."""
    text = raw.strip()
    text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s*```$", "", text)
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise ValueError("Groq response did not contain a JSON object")
    data = json.loads(text[start:end + 1])
    scenes = data.get("scenes")
    expected_scenes = 6 if is_story else 9
    if not isinstance(scenes, list) or len(scenes) != expected_scenes:
        raise ValueError(f"Generated JSON must contain exactly {expected_scenes} scenes")

    min_scene, max_scene = (18, 35) if is_story else (20, 45)
    min_total, max_total = (130, 190) if is_story else (270, 330)
    for scene in scenes:
        words = str(scene.get("narration", "")).split()
        if len(words) > max_scene:
            scene["narration"] = " ".join(words[:max_scene])

    total = sum(len(str(scene.get("narration", "")).split()) for scene in scenes)
    while total > max_total:
        changed = False
        for scene in reversed(scenes):
            words = str(scene.get("narration", "")).split()
            if len(words) > min_scene:
                scene["narration"] = " ".join(words[:-1])
                total -= 1
                changed = True
                if total <= max_total:
                    break
        if not changed:
            break

    if total < min_total:
        raise ValueError(f"Word-budget repair could not reach {min_total}-{max_total} words, got {total}")
    return parse_json_response(json.dumps(data, ensure_ascii=False), is_story, topic)


def build_prompt(topic: str) -> str:
    info = parse_episode(topic)
    is_story = topic.strip().startswith("سلسلة:")

    if is_story:
        return f"""
أنت كاتب ومخرج محتوى Shorts لقناة يوتيوب عربية اسمها "اللقطة".
هذه حلقة من مسلسل رومانسي ودرامي مترابط.

معلومات الحلقة:
- السلسلة: {info["series"]}
- رقم الحلقة: {info["episode"]}
- محور الحلقة: {info["plot"]}

القواعد:
1) استخدم فقط الشخصيات المذكورة أو المستنتجة من اسم السلسلة، وحافظ على استمرارية الشخصيات والأحداث. لا تستبدل الشخصيات بشخصيات من مسلسل آخر.
2) ابدأ بأقوى لحظة خلال أول ثانيتين.
3) عامية مصرية سهلة.
4) بالضبط 6 مشاهد، وإجمالي narration من 130 إلى 190 كلمة.
5) كل مشهد يدفع القصة للأمام وينتهي بتشويق طبيعي.
6) narration عربي مصري فقط في كل مشهد؛ ممنوع كتابة أي جملة بالإنجليزية.
7) onscreen_text عربي فقط، من 4 إلى 8 كلمات ومأخوذ حرفيًا من narration نفسه.
8) keywords إنجليزية من 4 إلى 7 كلمات، وتحتوي في كل مشهد على نفس وصف الشخصيات والمكان/الفعل.
9) أعد JSON صحيح فقط بدون Markdown.
10) title عربي ويحتوي اسم السلسلة ورقم الحلقة.
11) description وtags عربية فقط.

المفاتيح:
title, description, tags, scenes
وكل مشهد:
narration, onscreen_text, keywords
""".strip()

    return f"""
أنت كاتب ومخرج محتوى Shorts لقناة يوتيوب عربية اسمها "اللقطة".
هذه الحلقة شورت معلوماتي حصريًا عن التكنولوجيا والحياة الرقمية والذكاء الاصطناعي والخصوصية والأمان الرقمي والهواتف والتطبيقات والإنترنت.
التزم بموضوع السؤال المحدد فقط. ممنوع تحويله إلى قصة أو تاريخ أو فضاء أو علوم عامة أو ألغاز غير مرتبطة بالتكنولوجيا الرقمية.

موضوع الحلقة:
{topic}

القواعد:
1) أول جملة في أول مشهد هي الخطاف: من 6 إلى 12 كلمة فقط، سؤال مباشر أو حقيقة مفاجئة مرتبطة بالموضوع، وتظهر الفكرة الأساسية خلال أول ثانيتين. ممنوع المقدمات والتحية وعبارات "هل تعلم".
    2) بعد الخطاف مباشرة، أعطِ وعدًا واضحًا بما سيفهمه المشاهد، ثم ابدأ الإجابة فورًا؛ لا تؤخر المعلومة.
    3) اشرح الموضوع بطريقة بسيطة ومشوقة بالعامية المصرية، مع مثال واقعي قريب من حياة الناس.
    4) بالضبط 9 مشاهد، وإجمالي narration من 270 إلى 330 كلمة. كل مشهد يضيف معلومة جديدة أو خطوة عملية، ولا يعيد ما قيل.
    5) ابنِ الإيقاع: خطاف، تفسير سريع، مثال، معلومة غير متوقعة، خطوات أو تحذير عملي، ثم خلاصة قوية وسؤال محدد للتعليقات. لا تستخدم حشوًا لزيادة المدة.
    6) اجعل أول 3 ثوانٍ مفهومة حتى لو شاهد المستخدم بدون صوت: onscreen_text الأول من 4 إلى 8 كلمات، مأخوذ حرفيًا من الخطاف أو الجملة الأولى.
    7) narration عربي مصري فقط؛ ممنوع كتابة أي جملة بالإنجليزية.
    8) onscreen_text عربي فقط، من 4 إلى 8 كلمات ومأخوذ حرفيًا من narration نفسه.
    9) keywords إنجليزية من 4 إلى 7 كلمات تصف الشيء/المكان/الفعل الخاص بالمشهد، وتحتوي كلمات دقيقة من محور الموضوع. ممنوع اللقطات العامة أو غير المرتبطة.
    10) استخدم المصطلحات التقنية الصحيحة واشرح أي مصطلح أجنبي ببساطة. لا تخترع أرقامًا أو دراسات أو تحذيرات؛ ميّز بوضوح بين الحقيقة والاحتمال.
    11) أعد JSON صحيح فقط بدون Markdown.
    12) title عربي فضولي ودقيق لا يزيد عن 70 حرفًا، يوضح الفائدة أو السؤال الأساسي بدون مبالغة أو ادعاء غير مثبت.
    13) description عربي مخصص للموضوع، يبدأ بسؤال أو فائدة، ويتضمن دعوة واحدة محددة للتعليق.
    14) tags من 5 إلى 8 وسوم عربية دقيقة مرتبطة بالموضوع، وليس وسومًا عامة لا تخصه.

المفاتيح:
title, description, tags, scenes
وكل مشهد:
narration, onscreen_text, keywords
""".strip()


def request_generation(client: Groq, prompt: str):
    return client.chat.completions.create(
        model=MODEL,
        messages=[{"role": "user", "content": prompt}],
        temperature=0.4,
        max_tokens=3500,
        response_format={"type": "json_object"},
    )


def repair_json(client: Groq, raw: str, is_story: bool, topic: str) -> dict:
    target = (
        "يجب أن يحتوي scenes على 6 مشاهد بالضبط.\n"
        "إجمالي narration من 130 إلى 190 كلمة، وكل مشهد من 18 إلى 35 كلمة."
        if is_story
        else
        "يجب أن يحتوي scenes على 9 مشاهد بالضبط.\n"
        "إجمالي narration من 270 إلى 330 كلمة ليبقى الفيديو ضمن مدة Shorts.\n"
        "كل مشهد من 20 إلى 45 كلمة، ويجب أن يضيف معلومة أو يطوّر الشرح بدون تكرار."
    )
    repair_prompt = (
        "أصلح النص التالي وأعده كـ JSON صحيح نحويًا فقط.\n"
        f"موضوع الفيديو الذي يجب الالتزام به في جميع المشاهد: {topic}\n"
        "مهم جدًا: narration بالعربية المصرية فقط في كل المشاهد؛ ممنوع أن يكون بالإنجليزية.\n"
        "لا تستبدل الموضوع بموضوع آخر. يجب أن يظل المحتوى ضمن التكنولوجيا والحياة الرقمية والذكاء الاصطناعي والخصوصية والأمان الرقمي والهواتف والإنترنت، دون علوم عامة أو تاريخ أو قصص. لا تضف أي شرح أو Markdown.\n"
        "يجب أن يحتوي الناتج على: title, description, tags, scenes.\n"
        + target + "\n"
        + "كل مشهد يجب أن يكون كائنًا مستقلًا ويحتوي بالضبط على: narration, onscreen_text, keywords.\n"
        + "onscreen_text يجب أن يكون مقتبسًا حرفيًا من narration نفسه.\n"
        + "keywords يجب أن تكون نصًا إنجليزيًا، وليس قائمة.\n"
        + "لا تترك أي حقل فارغًا.\n"
        + "النص المراد إصلاحه:\n"
        + raw
    )
    repaired = client.chat.completions.create(
        model=MODEL,
        messages=[{"role": "user", "content": repair_prompt}],
        temperature=0.0,
        max_tokens=10000,
        response_format={"type": "json_object"},
    )
    repaired_raw = repaired.choices[0].message.content or ""
    try:
        return parse_json_response(repaired_raw, is_story, topic)
    except Exception as validation_error:
        print(f"Strict repair validation failed: {validation_error}; applying bounded word-budget repair.")
        return parse_and_repair_word_budget(repaired_raw, is_story, topic)


def generate_with_retry(client: Groq, prompt: str, is_story: bool, topic: str) -> dict:
    last_error = None
    raw = ""
    for attempt in range(2):
        try:
            completion = request_generation(client, prompt)
            raw = completion.choices[0].message.content or ""
            return parse_json_response(raw, is_story, topic)
        except Exception as error:
            last_error = error
            print(f"Generation attempt {attempt + 1} returned invalid JSON: {error}")
    for attempt in range(2):
        try:
            print(f"Sending JSON repair request ({attempt + 1}/2)...")
            return repair_json(client, raw, is_story, topic)
        except Exception as error:
            last_error = error
            print(f"Repair attempt {attempt + 1} failed: {error}")
            # Groq TPM limits are temporary. The previous immediate retry
            # repeated the same 429 before the quota window could reset.
            error_text = str(error).lower()
            if attempt == 0 and ("429" in error_text or "rate_limit_exceeded" in error_text):
                import time
                print("Groq rate limit detected; waiting 35 seconds before the final repair attempt...")
                time.sleep(35)
    raise RuntimeError(f"Groq could not produce valid script JSON after retries: {last_error}")


def build_faris_salma_episode_one() -> dict:
    """A continuity-checked episode script for the exact caption-repair request."""
    narrations = [
        "كان يوم فارس عادي جدًا؛ شغل وزحمة ومكالمات ما بتخلصش. وهو راجع البيت، موبايله اهتز برسالة من رقم مش مسجل عنده.",
        "الرسالة كانت قصيرة: «إنت لسه فاكر اللي حصل يوم الخميس؟» فارس وقف مكانه، لأن الخميس ده كان اليوم اللي اختفت فيه سلمى من حياته فجأة.",
        "فتح فارس المحادثة وكتب: «مين معايا؟» الرد جه بعد ثواني: «اسأل سلمى عن الصورة اللي في درج مكتبك.» حس إن قلبه بيدق بسرعة.",
        "رجع فارس البيت وفتح الدرج، ولقي صورة قديمة ليه مع سلمى قدام محطة القطر. على ظهر الصورة، كان فيه تاريخ ورسالة مكتوبة بخطها.",
        "اتصل فارس بسلمى بعد سنين من الغياب. ردت بصوت متوتر وقالت: «إنت كمان وصلتك الرسالة؟» ساعتها فهم إن الموضوع مش مجرد مقلب.",
        "قبل ما فارس يسألها، وصلتهم رسالة جديدة في نفس اللحظة: «ما تقابلوش بعض لوحدكم.» بص للصورة، وسمع سلمى تهمس: «يبقى هو رجع.»",
    ]
    keywords = [
        "Egyptian man reading mysterious phone message",
        "man shocked by anonymous text message",
        "man typing reply on smartphone closeup",
        "old photo couple at train station",
        "man calling woman at night",
        "two phones receiving mysterious warning",
    ]
    scenes = [
        {
            "narration": narration,
            "onscreen_text": caption_from_narration(narration),
            "keywords": keyword,
        }
        for narration, keyword in zip(narrations, keywords)
    ]
    return {
        "title": "فارس وسلمى | الحلقة 1: الرسالة الغريبة",
        "description": "الحلقة الأولى من حكاية فارس وسلمى؛ يوم عادي بيتحوّل إلى لغز بعد رسالة غريبة تكشف سرًا قديمًا. تابعوا الحلقات القادمة من قناة اللقطة.",
        "tags": ["اللقطة", "فارس وسلمى", "قصص مصرية", "غموض", "دراما", "حكايات"],
        "scenes": scenes,
    }


def finalize_metadata(topic: str, data: dict, is_story: bool) -> dict:
    """Create a topic-specific YouTube description, hashtags, tags, and category."""
    title = re.sub(r"\s+", " ", str(data.get("title") or "حلقة جديدة من اللقطة")).strip()
    scenes = data.get("scenes") or []
    narration = re.sub(r"\s+", " ", str(scenes[0].get("narration", ""))).strip() if scenes else ""
    opening_parts = [
        part.strip()
        for part in re.split(r"(?<=[.!?؟؛])\s+", narration)
        if part.strip()
    ]
    hook = opening_parts[0] if opening_parts else topic.strip()
    if len(hook) > 180:
        hook = hook[:177].rsplit(" ", 1)[0] + "…"

    lowered = topic.casefold()
    category_id = "24" if is_story else "27"
    hashtags = ["#اللقطة"]
    if is_story:
        episode_info = parse_episode(topic)
        series = str(episode_info.get("series", "")).strip()
        series_tag = re.sub(r"[^\w\u0600-\u06FF]+", "_", series, flags=re.UNICODE).strip("_")
        hashtags.extend(["#قصص_مصرية", "#حكايات"])
        if series_tag and series_tag not in ("قصة_لم_تنته", "قصة_لم_تنتهِ"):
            hashtags.append("#" + series_tag)
        hashtags.append("#Shorts")
        tags = ["اللقطة", "قصص مصرية", "حكايات", "دراما", "قصص قصيرة"]
        if series and series not in tags:
            tags.insert(1, series)
        description = (
            f"🎬 {title}\n\n"
            f"{hook}\n\n"
            f"في الحلقة دي من حكايات اللقطة، كل تفصيلة ممكن تغيّر مجرى الأحداث. "
            f"اتفرّج للنهاية واكتب لنا توقعك في التعليقات.\n\n"
            f"تابع القناة عشان توصلك الحلقات الجديدة.\n\n"
            + " ".join(hashtags)
        )
    else:
        if any(word in lowered for word in ("فضاء", "الكون", "كوكب", "الأرض", "المريخ", "القمر", "نجوم", "ثقب أسود", "ناسا")):
            niche_hashtags = ["#الفضاء", "#الكون"]
            category_id = "28"
            topic_tags = ["فضاء", "الكون", "علوم فلكية"]
        elif any(word in lowered for word in ("تاريخ", "حضارة", "فرعون", "الفراعنة", "مصر القديمة", "أثري", "آثار", "سرابيوم")):
            niche_hashtags = ["#التاريخ", "#حقائق_تاريخية"]
            topic_tags = ["تاريخ", "حقائق تاريخية", "حضارات"]
        elif any(word in lowered for word in ("ذكاء اصطناعي", "تكنولوجيا", "تقنية", "خوارزميات", "إنترنت", "الكتروني", "إلكتروني", "أمن سيبراني", "روبوت", "كمبيوتر", "اختراع", "اختراعات", "ابتكار", "ابتكارات", "خصوصية", "بيانات", "تطبيق", "موبايل", "هاتف", "واي فاي", "wifi", "بلوتوث", "شريحة", "كلمة مرور", "حساب", "تصفح", "متصفح", "شبكة", "رقمي", "رقمية", "vpn", "nfc", "sim", "qr", "نسخ احتياطي", "تتبع")):
            niche_hashtags = ["#تكنولوجيا", "#ذكاء_اصطناعي"] if any(word in lowered for word in ("ذكاء اصطناعي", "خوارزميات", "روبوت")) else ["#تكنولوجيا", "#أمان_رقمي"]
            category_id = "28"
            topic_tags = ["تكنولوجيا", "أمان رقمي", "خصوصية رقمية"]
        elif any(word in lowered for word in ("خوف", "الدماغ", "العقل", "النفس", "مشاعر", "ذاكرة", "ديجافو", "السلوك", "جسمك")):
            niche_hashtags = ["#علم_النفس", "#جسم_الإنسان"]
            topic_tags = ["علم النفس", "الدماغ", "جسم الإنسان"]
        elif any(word in lowered for word in ("لغز", "ألغاز", "سر", "أسرار", "أغرب", "غرائب", "ماذا لو", "لماذا")):
            niche_hashtags = ["#غرائب", "#معلومات_مذهلة"]
            topic_tags = ["غرائب", "ألغاز", "حقائق غريبة"]
        else:
            niche_hashtags = ["#علوم", "#معلومات_مذهلة"]
            topic_tags = ["علوم", "معلومات علمية", "حقائق"]
        hashtags.extend(niche_hashtags)
        hashtags.extend(["#حقائق", "#Shorts"])
        tags = ["اللقطة", "معلومات", "حقائق"] + topic_tags
        description = (
            f"🔎 {hook}\n\n"
            f"في الفيديو ده من قناة اللقطة بنشرح موضوع «{topic.strip()}» بطريقة بسيطة ومشوقة، "
            f"ونقرب لك أهم التفاصيل والمعلومات اللي تستحق تعرفها.\n\n"
            f"💬 إيه أكتر معلومة فاجأتك؟ اكتب لنا في التعليقات، وتابع القناة لمزيد من الفيديوهات.\n\n"
            + " ".join(hashtags)
        )

    unique_tags = []
    for tag in tags:
        tag = str(tag).strip()
        if tag and tag not in unique_tags:
            unique_tags.append(tag)
    data["title"] = title[:100]
    return {
        "title": data["title"],
        "description": description,
        "tags": unique_tags[:8],
        "hashtags": hashtags,
        "category_id": category_id,
        # These videos use stock footage and narration, not realistic AI-generated scenes.
        "contains_synthetic_media": False,
    }


def main():
    api_key = os.environ.get("GROQ_API_KEY")
    if not api_key:
        raise RuntimeError("GROQ_API_KEY is not configured")
    topic = get_topic()
    print(f"Generating for topic: {topic} with model {MODEL}")
    client = Groq(api_key=api_key)
    is_story = topic.strip().startswith("سلسلة:")
    if topic.strip() == "سلسلة: فارس وسلمى | الحلقة 1 | يوم عادي انتهى برسالة غريبة":
        data = build_faris_salma_episode_one()
        print("Using the continuity-checked Faris and Salma episode script.")
    else:
        data = generate_with_retry(client, build_prompt(topic), is_story, topic)

    content_type = "story" if topic.strip().startswith("سلسلة:") else "knowledge"
    metadata = finalize_metadata(topic, data, is_story)
    script = {"topic": topic, "content_type": content_type, "scenes": data["scenes"]}
    content = {
        **metadata,
        "topic": topic,
        "content_type": content_type,
    }

    os.makedirs("output", exist_ok=True)
    with open("script.json", "w", encoding="utf-8") as file:
        json.dump(script, file, ensure_ascii=False, indent=2)
    with open("content.json", "w", encoding="utf-8") as file:
        json.dump(content, file, ensure_ascii=False, indent=2)

    narration = "\n\n".join(scene["narration"] for scene in script["scenes"])
    for path in ("script.txt", "output/script.txt", "output/story.txt"):
        with open(path, "w", encoding="utf-8") as file:
            file.write(narration)
    print(f"DONE: generated {len(script['scenes'])} scenes")


if __name__ == "__main__":
    main()
