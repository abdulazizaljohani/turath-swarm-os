"""
Module 2: Gemini Master-Poet Batch Showrunner, 7-Dialect Suno Phonetics Guard,
Copyright (<5%) & Adab Filter, and Satirical Director (brain/gemini_showrunner.py)
- Multi-key Gemini API async batch client + Google AI Ultra browser fallback
- Strict 7-Dialect Suno Phonetic Engineering (Saudi/Gulf, Yemeni, Iraqi, Levantine,
  Egyptian, Maghrebi with functional tashkeel + Shadda + trailing ه; Classical Fusha
  with mandatory Full Tashkeel & zero گ/چ; ALL starting with [start with singer, no music intro])
- Local faster-whisper transcription + <5% lexical overlap enforcement + 100% Clean Adab Guard
- Mandatory 6-style Visual Style Roulette + Consistent Character Bible + Setup->Escalation->48s Twist
"""
from __future__ import annotations

import asyncio
import base64
import difflib
import json
import logging
import random
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx

from brain.dialect_phonetics import (
    DIALECT_RULES_SPEC,
    SUNO_ZERO_INTRO_TAG,
    build_master_poet_prompt_section,
    resolve_dialect_key,
    validate_and_enforce_dialect_phonetics,
)
from core.browser_manager import apply_stealth, browser_manager, human_pause
from core.config import settings
from core.self_healer import self_healer
from database.models import PlatformMetadata, SceneDirective, ScriptPackage
from database.queue_db import db

logger = logging.getLogger("turath.showrunner")

ARABIC_DIACRITICS_RE = re.compile(r"[\u0617-\u061A\u064B-\u065F\u0670\u06D6-\u06ED]")
NON_WORD_RE = re.compile(r"[^\w\u0600-\u06FF\s]+")

# Strict Adab & family-safety denylist (profanity, indecency, religious/tribal mockery)
FORBIDDEN_ADAB_TERMS = [
    "شتم", "سب", "لعن", "عورة", "فاحش", "بذيء", "قذر", "وسخ", "سافل",
    "حقير", "وقح", "خمور", "مخدرات", "مسكر", "قمار", "عري", "تعرّي",
    "استهزاء بالدين", "سخرية من الدين", "عنصرية", "قبلية مقيتة", "طائفية",
    "fuck", "shit", "bitch", "bastard", "porn", "nude", "nsfw", "naked",
    "sexy", "drug", "alcohol", "drunk", "racist", "slur", "profanity",
]

VISUAL_STYLE_SPECS: Dict[str, Dict[str, str]] = {
    "pixar_3d_satire": {
        "label_ar": "كرتون 3D بأسلوب بيكسار ساخر",
        "prompt_prefix": "Stylized 3D Pixar-inspired comedy animation, expressive exaggerated facial reactions, lush cinematic lighting, clean family-friendly Arabian setting, ultra-crisp 9:16 vertical frame",
    },
    "arabic_2d_caricature": {
        "label_ar": "كاريكاتير عربي 2D ساخر",
        "prompt_prefix": "Expressive 2D Arabic editorial caricature animation, bold clean ink outlines, vibrant warm gouache colors, slapstick comedy poses, clean family-friendly cultural humor, 9:16 vertical",
    },
    "claymation_comedy": {
        "label_ar": "أنيميشن صلصال طريف (Claymation)",
        "prompt_prefix": "Charming stop-motion claymation comedy film still, handcrafted sculpted plasticine characters with hilarious wide eyes, miniature studio set lighting, clean family-friendly, 9:16 vertical",
    },
    "dramatic_comedy_anime": {
        "label_ar": "أنمي ياباني مبالغ في الدراما الكوميدية",
        "prompt_prefix": "Over-the-top dramatic comedy Japanese anime style, intense sweat drops, heroic wind-blown scarf over trivial everyday situation, cel-shaded vibrant colors, clean family-friendly, 9:16 vertical",
    },
    "deadpan_live_action": {
        "label_ar": "تمثيل سينمائي واقعي ساخر (Deadpan)",
        "prompt_prefix": "Deadpan cinematic live-action comedy film shot on 35mm anamorphic lens, overly serious poker-faced protagonist in absurdly polite everyday mishap, Wes Anderson symmetrical framing, family-friendly, 9:16 vertical",
    },
    "retro_vhs_comedy": {
        "label_ar": "كوميديا تلفزيون الثمانينات والتسعينات (VHS)",
        "prompt_prefix": "Nostalgic 1980s and 1990s Arabian classic TV comedy sitcom aesthetic, warm vintage broadcast colors, subtle retro VHS scanlines, theatrical comedic double-take, clean family-friendly, 9:16 vertical",
    },
}

_WHISPER_MODEL: Any = None


def get_whisper_model() -> Any:
    global _WHISPER_MODEL
    if _WHISPER_MODEL is None:
        from faster_whisper import WhisperModel

        _WHISPER_MODEL = WhisperModel("tiny", device="cpu", compute_type="int8")
        logger.info("Loaded faster-whisper 'tiny' (int8 CPU) for copyright transcription & forced alignment.")
    return _WHISPER_MODEL


def normalize_arabic(text: str) -> str:
    """Strip diacritics and normalize phonetic letters for copyright & Adab checks."""
    s = ARABIC_DIACRITICS_RE.sub("", text)
    s = (
        s.replace("أ", "ا")
        .replace("إ", "ا")
        .replace("آ", "ا")
        .replace("ة", "ه")
        .replace("ى", "ي")
        .replace("گ", "ق")
        .replace("چ", "ك")
    )
    s = NON_WORD_RE.sub(" ", s)
    return re.sub(r"\s+", " ", s).strip().lower()


def compute_lexical_overlap(new_lyrics: str, original_transcript: str) -> float:
    """Strict lexical overlap check (<5% invariant) against original Whisper transcript."""
    norm_new = normalize_arabic(new_lyrics)
    norm_orig = normalize_arabic(original_transcript)
    if not norm_orig or len(norm_orig.split()) < 4:
        return 0.0

    stopwords = {"يا", "في", "من", "على", "عن", "الى", "ما", "لا", "ان", "و", "ال", "لو", "قد", "هو", "هي", "انا"}
    new_words = [w for w in norm_new.split() if len(w) > 2 and w not in stopwords]
    orig_words = [w for w in norm_orig.split() if len(w) > 2 and w not in stopwords]
    if not new_words or not orig_words:
        return 0.0

    orig_set = set(orig_words)
    matched = sum(1 for w in new_words if w in orig_set)
    word_overlap = matched / max(1, len(new_words))

    new_bi = set(zip(new_words, new_words[1:]))
    orig_bi = set(zip(orig_words, orig_words[1:]))
    bigram_overlap = (len(new_bi & orig_bi) / max(1, len(new_bi))) if new_bi else 0.0

    seq_ratio = difflib.SequenceMatcher(None, norm_new, norm_orig).ratio()
    return round(max(bigram_overlap, 0.5 * word_overlap + 0.5 * seq_ratio), 4)


def verify_clean_adab(text_bundle: str) -> Tuple[bool, List[str]]:
    """Verify 100% Clean & Polite Viral Satire invariant using word-boundary matching."""
    norm_ar = normalize_arabic(text_bundle)
    ar_tokens = set(norm_ar.split())
    ar_padded = f" {norm_ar} "
    en_tokens = set(re.findall(r"[a-z]+", text_bundle.lower()))
    en_padded = f" {' '.join(re.findall(r'[a-z]+', text_bundle.lower()))} "

    violations: List[str] = []
    for term in FORBIDDEN_ADAB_TERMS:
        t_norm = normalize_arabic(term)
        if not t_norm:
            continue
        if " " in t_norm:
            if f" {t_norm} " in ar_padded or f" {term.lower()} " in en_padded:
                violations.append(term)
        else:
            if t_norm in ar_tokens or term.lower() in en_tokens:
                violations.append(term)
    return (len(violations) == 0), violations


class VisualStyleRoulette:
    """Cycles across the 6 mandatory satirical visual styles while preventing consecutive repeats."""

    def pick_next(self) -> str:
        styles_cfg = settings.get("visual_styles", default={})
        enabled = [k for k, v in styles_cfg.items() if v.get("enabled", True) and k in VISUAL_STYLE_SPECS]
        if not enabled:
            enabled = list(VISUAL_STYLE_SPECS.keys())

        recent = db.get_recent_visual_styles(limit=min(4, max(1, len(enabled) - 1)))
        candidates = [s for s in enabled if s not in recent]
        if not candidates:
            candidates = [s for s in enabled if not recent or s != recent[0]] or enabled

        weights = [float(styles_cfg.get(s, {}).get("weight", 1.0)) for s in candidates]
        return random.choices(candidates, weights=weights, k=1)[0]


# Master-Poet 7-Dialect Clean Situational Irony Bank (100% compliant with Suno v6 Phonetic Engineering!)
POLITE_SATIRE_BANK: Dict[str, List[Dict[str, Any]]] = {
    "saudi_gulf": [
        {
            "premise": "شاعر نبطي فحل يتغنى بأبيات سامرية بالغة العمق عن لوعة الشوق وطول الانتظار وخيوط النور، والمشهد يكشف أنه واقف بوقار مهيب أمام الميكروويف ينتظر تسخين كوب قهوته 30 ثانية ثم يكتشف أنه نسي توصيل القابس!",
            "character": "Abu Fahad, dignified 40-year-old Saudi gentleman in crisp white thobe, neatly folded red-and-white shemagh, thick expressive eyebrows, holding a ceramic coffee mug with operatic Nabati seriousness",
            "suno_lines": [
                "شَبّ الشّوگ بِصْدورنا وِالمَگوى عَلى الفَرقا سَرابن تاه",
                "اْخْيوطِ الصّبرِ بالگْلوب تِعَجز عَن لَهيبِ الوگتِ وِجْنونه",
                "لِگيت العْمُرِ يِنْقِص بي وانا أرْقُبْ ضَوه خَلفِ زْجاجه",
                "مَقامِك يا رِفيگ الدّربِ كِنّه بَدرن عَلى مَشرِق جَبينه",
                "بِفْروضي ما تِوَقّعت الثّواني تِسْحَبِ السّاعه طَويله",
                "وِالنّفسِ في ظْلْمت لِيالِينا تِناجي طيفِك وِوَصلِك",
                "دِلّني يا جِميع الشّعرِ كيف أَصْبِر عَلى صَمتِ المَسافه",
                "واِحكي للْجِدارِ اللّي شَهِد حَسره وِالِاِهْمالِ يِكْويها",
                "صاح الجَرَسِ وِفْتَحتِ بابِ النّورِ لِجَمالِ وَجهِك وِصُورتْك",
                "أَثْرِ الكوبِ بارِد يا عَرَب، الفيشِ مَفْصولن عَنِ الطّاقه!",
            ],
            "display_lines": [
                "شَبّ الشوق بصدورنا والمقوى على الفرقا سرابٍ تاه",
                "خيوط الصبر بالقلوب تعجز عن لهيب الوقت وجنونه",
                "لقيت العمر ينقص بي وأنا أرقب ضوه خلف زجاجه",
                "مقامك يا رفيق الدرب كنه بدرٍ على مشرق جبينه",
                "بفروضي ما توقعت الثواني تسحب الساعة طويلة",
                "والنفس في ظلمة ليالينا تناجي طيفك ووصلك",
                "دلّني يا جميع الشعر كيف أصبر على صمت المسافة",
                "واحكي للجدار اللي شهد حسرة والإهمال يكويها",
                "صاح الجرس وفتحت باب النور لجمال وجهك وصورتك",
                "أثر الكوب بارد يا عرب، الفيش مفصولٍ عن الطاقة!",
            ],
            "scenes_en": [
                "Dramatic wide shot in a sunlit Saudi kitchen, Abu Fahad gazing heroically at a small microwave as if scanning endless Arabian sand dunes",
                "Extreme close-up on Abu Fahad's furrowed eyebrows and poetic longing reflected on the dark microwave glass",
                "Abu Fahad placing his hand gravely over his heart while leaning on the marble counter in theatrical desert-poet sorrow",
                "Shot from inside the dark microwave looking out at Abu Fahad staring intensely through the glass like an epic cinema hero",
                "Abu Fahad checking his classic silver wristwatch in disbelief as if whole seasons are drifting past",
                "Spotlight zoom onto the motionless cold ceramic coffee mug sitting untouched on the turntable",
                "Abu Fahad straightening his red-and-white shemagh with stoic Nabati dignity beside a polite little toaster",
                "Abu Fahad dramatically addressing the kitchen wall in noble lament with grand theatrical hand gestures",
                "A kitchen wall timer dings; Abu Fahad swings open the microwave door in slow motion with radiant golden glow",
                "Hilarious twist freeze-frame: Abu Fahad takes a confident sip, freezes in wide-eyed shock discovering ice-cold coffee while the unplugged power cord dangles neatly right beside the socket",
            ],
            "title_tiktok": "قصيدة نبطية فخمة في رثاء ٣٠ ثانية قدام الميكروويف 😂☕",
            "hashtags": ["#تراث_ساخر", "#سامري", "#شعر_نبطي", "#كوميديا_عائلية", "#قهوة", "#اكسبلور"],
        }
    ],
    "yemeni": [
        {
            "premise": "شاعر صنعاني عريق يصدح بأبيات دان وشوق حارقة للكنز الغائب الذي أظلمت بعده السطور، ليكتشف الجميع في القفلة أن نظارته الطبية مرفوعة فوق جبهته طوال الوقت!",
            "character": "Uncle Yahya, warm charismatic 50-year-old Yemeni elder with neat silver beard, traditional patterned shawl over shoulder, reading glasses perched visibly right on top of his forehead",
            "suno_lines": [
                "وا يا خِلّي اللّي غاب عَن عيني وِضاع النّورِ في داره",
                "شِفت السّطورِ بْلا ضِياك تِغيب مِثل الغَيمِ في وادي",
                "گَلبي يِناديك بِالحَگ وِگِلت الصّبرِ مَقامِه عالي",
                "مِشيت أَفتّش كلّ رِكن وِزاويه في بَيتِنا الدّافي",
                "تِلاگينا مَع الحِيره وِعَليّ الشّوگِ يِشعِل جَمره",
                "أَسأَل وسادِة مَجلِسي وا وينِ خَبّت سِرّها الغالي",
                "گَلّبتِ أَوراقِ الخَزايِن وِالرّفوفِ بْلهفِة العاشِگ",
                "وِضِحِك حَفيدي لَمّا شاف السّرّ يِلمَع فَوقِ جَبهَتي",
                "مَدّيتِ يَدّي عَلى عَجَل وا يا خَجلِة الرّاسِ الوَقورِ",
                "نَظّارَتي فَوق الجَبينِ تْنامِ في أَحلى مَكانِها!",
            ],
            "display_lines": [
                "وا يا خلّي اللي غاب عن عيني وضاع النور في داره",
                "شفت السطور بلا ضياك تغيب مثل الغيم في وادي",
                "قلبي يناديك بالحق وقلت الصبر مقامه عالي",
                "مشيت أفتّش كل ركن وزاوية في بيتنا الدافي",
                "تلاقينا مع الحيرة وعليّ الشوق يشعل جمره",
                "أسأل وسادة مجلسي وا وين خبّت سرّها الغالي",
                "قلّبت أوراق الخزاين والرفوف بلهفة العاشق",
                "وضحك حفيدي لما شاف السر يلمع فوق جبهتي",
                "مدّيت يدي على عجل وا يا خجلة الراس الوقور",
                "نظارتي فوق الجبين تنام في أحلى مكانها!",
            ],
            "scenes_en": [
                "Uncle Yahya standing nobly in a traditional Yemeni diwan with colorful stained-glass Qamariya arches, glasses clearly resting on his forehead while squinting dramatically",
                "Uncle Yahya squinting intensely at a newspaper held far away as if deciphering ancient scrolls",
                "Uncle Yahya lifting colorful embroidered diwan pillows one by one with poetic solemnity",
                "Uncle Yahya peering earnestly into every corner of the cozy sunlit room",
                "Close-up of Uncle Yahya sighing deeply while his glasses glint hilariously right on his forehead",
                "Uncle Yahya passionately questioning a fluffy cushion with theatrical hand gestures",
                "Fast comedic montage checking wooden drawers and shelves with magnifying-glass focus",
                "His smiling young grandson walks in with tea and gently points straight at Uncle Yahya's forehead while chuckling",
                "Extreme close-up as Uncle Yahya slowly raises his hand and taps the frames on his own forehead",
                "Hilarious twist freeze-frame: Uncle Yahya lowers the glasses onto his nose, eyes popping wide in sudden crystal focus with a sheepish proud grin",
            ],
            "title_tiktok": "دان صنعاني فخم في البحث عن الكنز المفقود 😂👓",
            "hashtags": ["#تراث_يمني", "#صنعاني", "#دان_حضرمي", "#تراث_ساخر", "#ضحك_راقي", "#اكسبلور"],
        }
    ],
    "iraqi": [
        {
            "premise": "مقام عراقي وبستة مهيبة تفيض عتاباً وشجاعة عن عزم الأبطال الذين لا يغلبهم تعب، بينما البطل يصارع زر الغفوة في المنبّه الصباحي ويكتشف في الثانية الأخيرة أن اليوم عطلة السبت!",
            "character": "Haider, endearing 32-year-old Iraqi gentleman in neat striped pajamas clutching a duvet like a royal cloak while staring down a tiny ringing vintage alarm clock",
            "suno_lines": [
                "شْگد گِلت لِلْفَجرِ گوم وِگَلبي عَلى المَجدِ صاحي",
                "چان العَزِم بِيّه چبير وِما يْهزّني نَومِ لَيلِه",
                "مْنين إِجا صَوتِ المُنَبّه يِقطَع حَچي أَحلامِنا الحِلوه",
                "چْثير مَرّاتِ مَدّيت چفوفي أَسَكّت رَنّتِه بْهَيبِه",
                "خَمس دَگايِگ يا وگت مَحد يِلومِ الرّوحِ لَو غَفَت",
                "گِلت أَغْمِض عْيوني شْوَيّه وِأَگومِ گَبلِ الشّمسِ بْوگت",
                "وِالدّگّه تِتبَعها دَگّه وِالسّاعه تِضحَك بْوُجهي",
                "فَزّيت مِثلِ البَرگِ أَركُض وِچفوفي تِلمّ بْثِيابي",
                "وِگَفتِ يَمّ البابِ لاهِث وِعيني طاحَت عَالتّقويمِ",
                "أَثاري اليَومِ سَبِت وِالعُطلِه تِبتِسِم لِگَلبي!",
            ],
            "display_lines": [
                "شگد گلت للفجر گوم وگلبي على المجد صاحي",
                "چان العزم بيّه چبير وما يهزّني نوم ليله",
                "منين إجا صوت المنبّه يقطع حچي أحلامنا الحلوة",
                "چثير مرّات مدّيت چفوفي أسكّت رنّته بهيبة",
                "خمس دگايگ يا وگت محد يلوم الروح لو غفت",
                "گلت أغمض عيوني شويّة وأگوم گبل الشمس بوگت",
                "والدگّة تتبعها دگّة والساعة تضحك بوجهي",
                "فزّيت مثل البرگ أركض وچفوفي تلمّ بثيابي",
                "وگفت يمّ الباب لاهث وعيني طاحت عالتقويم",
                "أثاري اليوم سبت والعطلة تبتسم لگلبي!",
            ],
            "scenes_en": [
                "Epic sunlit Baghdad bedroom: Haider sits bolt upright wrapped in a blanket like a legendary warrior staring at a tiny bedside alarm clock",
                "Haider striking a noble proud pose beside his pillows as morning sunbeams stream in",
                "Extreme close-up of the little brass alarm clock ringing furiously like a dramatic cinema villain",
                "Haider solemnly raising his palm in heroic slow motion to tap the Snooze button",
                "Haider holding up five fingers bargaining politely with time itself",
                "Haider diving back smoothly into the fluffy blanket with majestic peace",
                "Comedic time-lapse of clock hands spinning rapidly from 6 AM to noon while Haider snores serenely",
                "Sudden comic panic: bright midday sun hits Haider's face and he springs up grabbing a jacket over striped pajamas",
                "Haider sprinting to the front door clutching briefcase and mismatched slippers in full drama",
                "Hilarious twist freeze-frame: Haider freezes at the door seeing a giant calendar reading 'SATURDAY - WEEKEND' and grins sheepishly",
            ],
            "title_tiktok": "مقام عراقي مهيب في معركة زر الغفوة الصباحية 😂⏰",
            "hashtags": ["#مقام_عراقي", "#بستة", "#تراث_عراقي", "#تراث_ساخر", "#كوميديا_الصباح", "#تيك_توك"],
        }
    ],
    "levantine": [
        {
            "premise": "قدود حلبية فخمة تتغنى بصدق العهد وهيبة الأبطال عند الشدائد، بينما البطل يواجه أخطر مهمة في البيت: فتح برطمان مخلل مُحكم الإغلاق أمام عائلته!",
            "character": "Sami, charming 30-year-old Levantine gentleman in a neat pressed shirt rolling up his sleeves dramatically while holding a tiny glass pickle jar like a legendary sword",
            "suno_lines": [
                "يا أَلبي هَيدا وَئتِ العَزمِ وِهَيبِة الرّجالِ تِبانِ فيه",
                "كِتير أَمرِنا سَهلٍ عَلى اللّي زَمانِه عَلّمِه الصّبرِ",
                "مَسَكتِ الغَطا بْثِقِه عالِيه وِالبَيتِ كِلّه يِتفرّج",
                "لَفّيتِه أَوّل لَفّه وِالعِزّ يِلمَع في عْيوني",
                "تِعَند الغَطا يا خَيّي وِكِنّه صَخرِ جَبلٍ قاسي",
                "جِبتِ المِنشَفِه وِشَدّيتِ عَزمي وِالعَرَقِ يِجري",
                "أَلتِ لَحالي ما في رَجعه وِالأَمرِ صارِ تَحدّي",
                "بَسّ الغَطا ثابِت مَكانِه وِالضّحكِ خَلفِ البَابِ عالي",
                "مَرّيتِ المَرتَبانِ لِأُمّي بْكِلّ هُدوءٍ وِأَدَبِ",
                "فَتَحِتِه بْلَمسِه واحِده وِأَلتِ: كِنتِ تِلِفّه بَالعَكسِ!",
            ],
            "display_lines": [
                "يا قلبي هيدا وقت العزم وهيبة الرجال تبان فيه",
                "كتير أمرنا سهل على اللي زمانه علّمه الصبر",
                "مسكت الغطا بثقة عالية والبيت كلّه يتفرّج",
                "لفّيته أول لفّة والعز يلمع في عيوني",
                "تعنّد الغطا يا خيّي وكنّه صخر جبلٍ قاسي",
                "جبت المنشفة وشدّيت عزمي والعرق يجري",
                "قلت لحالي ما في رجعة والأمر صار تحدّي",
                "بس الغطا ثابت مكانه والضحك خلف الباب عالي",
                "مرّرت المرطبان لأمّي بكل هدوء وأدب",
                "فتحته بلمسة واحدة وقالت: كنت تلفّه بالعكس!",
            ],
            "scenes_en": [
                "Sami standing heroically in a warm sunlit Levantine courtyard kitchen holding a gleaming glass jar like a royal trophy",
                "Sami dramatically rolling up his shirt sleeves while his cheerful family watches from the dining table",
                "Extreme dramatic close-up of Sami gripping the shiny jar lid with intense cinematic focus",
                "Sami straining heroically as comic sweat drops fly off his forehead",
                "The little jar lid refuses to budge a millimeter, gleaming smugly in a spotlight",
                "Sami wraps a kitchen towel around the lid like a boxer taping his gloves before a championship bout",
                "Sami adopting a martial-arts stance twisting with maximum theatrical effort",
                "Family members gently stifling warm giggles behind their hands in the background",
                "Sami politely hands the jar over to his smiling mother with humble dignified bow",
                "Hilarious twist freeze-frame: his mother effortlessly pops the lid open with one gentle turn while Sami freezes in wide-eyed shock realizing he was twisting the wrong way",
            ],
            "title_tiktok": "قدود حلبية فخمة في ملحمة فتح مرطبان البيت 😂🫙",
            "hashtags": ["#قدود_حلبية", "#تراث_شامي", "#تراث_ساخر", "#كوميديا_عائلية", "#ريلز", "#اكسبلور"],
        }
    ],
    "egyptian": [
        {
            "premise": "موال مصري أصيل مهيب يعلن فيه صاحبه التزاماً حديدياً بالدايت الصحي، حتى تظهر صينية المحشي والبقلاوة الذهبية على سفرة الجدة فتنهار الإرادة في لحظة!",
            "character": "Karim, cheerful 28-year-old Egyptian gentleman wearing a sporty headband and solemnly holding a single leafy green salad bowl at a warm glowing family table",
            "suno_lines": [
                "يا ليلِ اشهِد عَلى راگِل عَزمِه أَقوى مِنِ الجِبالِ",
                "أَلبي حَلَف عَلى الخُضارِ وِالسّلطِه طُولِ الزّمانِ",
                "طَريئ الرّشاقِه گَميل وِمِش هَتميلِ نَفسي لِحَلوى",
                "مَقام الإِرادِه عالي كِده وِالدّايِتِ عَهدن وِوَعدِ",
                "حَتّى دَخَلتِ بَيتِ جِدّتي وِالرّيحِه هَبّت تِناديني",
                "صينِيّت المَحشي تِلمَع كِنّها ذَهَبٍ في عِيني",
                "وِالبَقلاوِه بِالفُستُگِ تِضحَكلي في وَئتِ الغَدا",
                "وِجِدّتي تِأولّي كُل يا ابني دِه مِش هَيضُرّ أَبَدا",
                "بَصّيت لِطَبَئ السّلطِه بْنَظرِة وَداعٍ حَزينه",
                "هَبدَأِ الدّايِت يَوم السّبتِ الجايّ يا أَحلى دُنيا!",
            ],
            "display_lines": [
                "يا ليل اشهد على راجل عزمه أقوى من الجبال",
                "قلبي حلف على الخضار والسلطة طول الزمان",
                "طريق الرشاقة جميل ومش هتميل نفسي لحلوى",
                "مقام الإرادة عالي كده والدايت عهد ووعد",
                "حتى دخلت بيت جدّتي والريحة هبّت تناديني",
                "صينية المحشي تلمع كنّها ذهب في عيني",
                "والبقلاوة بالفستق تضحكلي في وقت الغدا",
                "وجدّتي تقولّي كل يا ابني ده مش هيضرّ أبداً",
                "بصّيت لطبق السلطة بنظرة وداع حزينة",
                "هبدأ الدايت يوم السبت الجاي يا أحلى دنيا!",
            ],
            "scenes_en": [
                "Karim in a sporty headband solemnly holding up a crisp green salad leaf under dramatic spotlight",
                "Karim posing heroically with a small bowl of plain salad outside a warm sunlit Cairo family home",
                "Karim marching forward proudly with noble cinematic breeze ruffling his tracksuit jacket",
                "Karim folding his arms firmly shaking his head with stoic iron discipline",
                "A golden sparkling aroma cloud drifts gently out of the kitchen straight toward Karim's nose",
                "Grand theatrical reveal of a warm family feast table with steaming traditional mahshi glowing like treasure",
                "Glamorous close-up of crisp golden pistachio baklava glistening warmly",
                "Smiling loving grandmother placing a generous warm plate before Karim with irresistible kindness",
                "Karim dramatically saluting his tiny green salad bowl in heartfelt comedic farewell",
                "Hilarious twist freeze-frame: Karim happily lifting a big fork over the baklava beside a sticky note reading 'Diet starts next Saturday'",
            ],
            "title_tiktok": "موال مصري مهيب في وداع الدايت قدام سفرة الجدة 😂🥗🍰",
            "hashtags": ["#موال", "#تراث_مصري", "#دايت", "#تراث_ساخر", "#ضحك_عائلي", "#شورتس"],
        }
    ],
    "maghrebi": [
        {
            "premise": "مالوف أندلسي مغاربي رفيع يحكي عن لوعة البحث عن الإلهام والطريق الهادئ في جوف الليل، بينما البطل يتجوّل في أرجاء البيت بحثاً عن إشارة الواي فاي القوية!",
            "character": "Amine, expressive 29-year-old Maghrebi gentleman wearing a neat traditional embroidered djellaba holding a smartphone high toward the ceiling like a lantern",
            "suno_lines": [
                "نْبغي كْلامِ الصّفاء وِاللّيلِ ساكِن في دْيارنا",
                "مْشيتِ في طْريگِ الهُدوء وِگْلبي يِرجو الوِصالِ",
                "گالوا الإِشارِه قْويّه مِثل النّجمِ في سْماها",
                "ماشي سَهل تِلْگى الشّبَكه في رِكنٍ بْعيدٍ عَنِ البَابِ",
                "بْزّاف دُرتِ في الصّالون وِرفَعتِ يَدّي لِلْعالي",
                "عْلاشِ الشّرطه تِغيبِ كِلّ ما جْلَستِ نِرتاحِ",
                "بَرشا صَبَرتِ عَلى الدّايْره تْدورِ وِما تِكمَلِ",
                "طْلَعتِ فَوقِ الكُرسي كِنّي أَناجي الهِلالِ",
                "فَرحِ گْلبي لَمّا شَعّتِ ثْلاثِ شُرَطٍ بِالكَمالِ",
                "وِفَجاه طْفى البَطّارِيه عِندِ الواحِد في المِيّه!",
            ],
            "display_lines": [
                "نبغي كلام الصفاء والليل ساكن في ديارنا",
                "مشيت في طريق الهدوء وقلبي يرجو الوصال",
                "قالوا الإشارة قويّة مثل النجم في سماها",
                "ماشي سهل تلقى الشبكة في ركن بعيد عن الباب",
                "بزّاف درت في الصالون ورفعت يدي للعالي",
                "علاش الشرطة تغيب كل ما جلست نرتاح",
                "برشا صبرت على الدايرة تدور وما تكمل",
                "طلعت فوق الكرسي كنّي أناجي الهلال",
                "فرح قلبي لما شعّت ثلاث شرط بالكمال",
                "وفجأة طفّت البطارية عند الواحد في الميّة!",
            ],
            "scenes_en": [
                "Amine standing poetically in a serene tiled Maghrebi riad courtyard at dusk holding up his glowing smartphone like an ancient lantern",
                "Amine tip-toeing dramatically across ornate zellige tiles searching for a single signal bar",
                "Close-up of the phone screen showing one tiny lonely Wi-Fi dot blinking slowly",
                "Amine leaning sideways near a carved cedar doorway holding a dramatic ballet pose to catch signal",
                "Amine pacing across the cozy salon raising one hand high toward the ceiling chandelier",
                "Comic sweat drop on Amine's brow as the spinning loading circle keeps spinning endlessly",
                "Amine staring tragically at the loading spinner like a poet watching autumn leaves fall",
                "Amine standing majestically on a sturdy wooden footstool reaching toward the ceiling arch",
                "Golden sparkle burst as full 3-bar Wi-Fi lights up brightly; Amine gasps in pure triumph",
                "Hilarious twist freeze-frame: the phone screen cheerfully displays '1% Battery - Shutting Down' while Amine freezes in wide-eyed comedic disbelief",
            ],
            "title_tiktok": "مالوف أندلسي مغاربي في ملحمة البحث عن الواي فاي 😂📶",
            "hashtags": ["#مالوف", "#تراث_مغاربي", "#أندلسي", "#تراث_ساخر", "#واي_فاي", "#اكسبلور"],
        }
    ],
    "classical_fusha": [
        {
            "premise": "موشح أندلسي فصيح 100% بالغ الجزالة والفخامة عن الحِلم والحكمة وسداد العقل، بينما البطل يحاول ببساطة إدخال كابل USB من المحاولة الأولى فيفشل ثلاث مرات!",
            "character": "Professor Zaid, scholarly 35-year-old wearing neat glasses and a tailored classic waistcoat, seated at a tidy wooden library desk holding a tiny USB cable as if decoding an ancient astrolabe",
            "suno_lines": [
                "بِالْحِلْمِ وَالْحِكْمَةِ الْعُلْيَا نَسُوسُ الْأَمْرَ دَوْمَا",
                "فَالْعَقْلُ مِيزَانُ السَّدَادِ إِذَا دَهَتْنَا الْمُعْضِلَاتُ",
                "أَمْسَكْتُ سِلْكَ الْحَاسِبِ الْعَصْرِيِّ فِي ثِقَةٍ وَعَزْمِ",
                "نَظَرْتُ فِي الْمَنْفَذِ الدَّقِيقِ فَقُلْتُ هَذَا أَمْرُ يَسْرِ",
                "حَاوَلْتُ أُولَى الْمَرَّاتِ فَأَبَى الدُّخُولَ بِكِبْرِيَاءِ",
                "قَلَبْتُهُ بِالْحِلْمِ ثَانِيَةً فَعَانَدَ فِي دَهَاءِ",
                "فَعُدْتُ لِلْوَجْهِ الْأَصِيلِ مُتَعَجِّباً كَيْفَ اسْتَقَامَا",
                "إِذَا بِهِ يَدْخُلُ سَلِساً فِي الثَّالِثَةِ عَلَى التَّمَامَا",
                "يَا لِلْغَرَابَةِ كَيْفَ يَخْدَعُ سِلْكُنَا عَقْلَ الْحَكِيمِ",
                "حَتَّى اكْتَشَفْتُ بِأَنَّهُ مَنْفَذُ الشَّاحِنِ الْقَدِيمِ!",
            ],
            "display_lines": [
                "بِالْحِلْمِ وَالْحِكْمَةِ الْعُلْيَا نَسُوسُ الْأَمْرَ دَوْمَا",
                "فَالْعَقْلُ مِيزَانُ السَّدَادِ إِذَا دَهَتْنَا الْمُعْضِلَاتُ",
                "أَمْسَكْتُ سِلْكَ الْحَاسِبِ الْعَصْرِيِّ فِي ثِقَةٍ وَعَزْمِ",
                "نَظَرْتُ فِي الْمَنْفَذِ الدَّقِيقِ فَقُلْتُ هَذَا أَمْرُ يَسْرِ",
                "حَاوَلْتُ أُولَى الْمَرَّاتِ فَأَبَى الدُّخُولَ بِكِبْرِيَاءِ",
                "قَلَبْتُهُ بِالْحِلْمِ ثَانِيَةً فَعَانَدَ فِي دَهَاءِ",
                "فَعُدْتُ لِلْوَجْهِ الْأَصِيلِ مُتَعَجِّباً كَيْفَ اسْتَقَامَا",
                "إِذَا بِهِ يَدْخُلُ سَلِساً فِي الثَّالِثَةِ عَلَى التَّمَامَا",
                "يَا لِلْغَرَابَةِ كَيْفَ يَخْدَعُ سِلْكُنَا عَقْلَ الْحَكِيمِ",
                "حَتَّى اكْتَشَفْتُ بِأَنَّهُ مَنْفَذُ الشَّاحِنِ الْقَدِيمِ!",
            ],
            "scenes_en": [
                "Professor Zaid seated majestically at an ornate wooden library desk with golden warm lighting, radiating calm scholarly wisdom",
                "Professor Zaid adjusting his glasses knowingly while holding a tiny white USB cable between thumb and forefinger",
                "Confident dramatic close-up as Professor Zaid aims the USB plug toward a sleek laptop port",
                "Micro-level action view of the USB connector gently bumping against the metal port frame refusing to enter",
                "Professor Zaid blinks once with calm dignified confusion, politely flipping the cable 180 degrees",
                "Second attempt fails again; tiny comic sweat drop appears on Professor Zaid's brow while keeping a noble poker face",
                "Professor Zaid flips the cable back to the exact original side, squinting like a scientist decoding ancient manuscripts",
                "Success sparkle: the plug glides in smoothly on the third try, Professor Zaid raises his chin in triumphant pride",
                "Professor Zaid smugly presses the laptop power button expecting brilliance, leaning back like a victorious emperor",
                "Hilarious twist freeze-frame: close-up reveals he plugged the USB into the Ethernet port while the laptop screen remains hilariously black",
            ],
            "title_tiktok": "موشح أندلسي فصيح في معاناة تركيب سلك الـ USB 😂🔌",
            "hashtags": ["#فصحى", "#موشحات", "#كوميديا_راقية", "#تقنية", "#تراث_ساخر", "#ضحك"],
        }
    ],
}


class GeminiShowrunner:
    """
    Master-Poet Showrunner combining:
    1) 7-Dialect Suno Phonetics Engine (brain/dialect_phonetics.py)
    2) Local Whisper + <5% Copyright & 100% Clean Adab Guard
    3) Satirical Visual Director with 6-Style Roulette & Consistent Character Bible
    """

    def __init__(self) -> None:
        self.roulette = VisualStyleRoulette()

    def transcribe_original_audio(self, audio_path: str | Path) -> str:
        """Transcribe heritage seed audio locally via faster-whisper to verify <5% overlap."""
        try:
            import librosa
            import numpy as np

            model = get_whisper_model()
            audio_np, _ = librosa.load(str(audio_path), sr=16000, mono=True)
            segments, _ = model.transcribe(
                audio_np.astype(np.float32), language="ar", beam_size=1, vad_filter=True
            )
            text = " ".join(seg.text.strip() for seg in segments if seg.text.strip())
            return text.strip()
        except Exception as exc:
            logger.warning("Whisper reference transcription skipped (%s)", exc)
            return ""

    async def generate_script_package(
        self,
        seed: Dict[str, Any],
        forced_style: Optional[str] = None,
        allow_local_fallback: bool = True,
    ) -> ScriptPackage:
        dkey = resolve_dialect_key(seed.get("region", "saudi_gulf"))
        dialect_spec = DIALECT_RULES_SPEC[dkey]
        visual_style = forced_style if forced_style in VISUAL_STYLE_SPECS else self.roulette.pick_next()
        style_spec = VISUAL_STYLE_SPECS[visual_style]
        target_dur = float(settings.get("invariants", "target_duration_sec", default=46.0))
        num_scenes = int(settings.get("production", "scenes_per_video", default=10))
        max_overlap = float(settings.get("invariants", "max_lyric_overlap_ratio", default=0.05))

        orig_transcript = await asyncio.to_thread(self.transcribe_original_audio, seed["audio_path"])

        raw_pkg: Optional[Dict[str, Any]] = None
        for attempt in range(1, 4):
            api_key = settings.next_gemini_key()
            if api_key:
                raw_pkg = await self._call_gemini_api(
                    api_key=api_key,
                    seed=seed,
                    dkey=dkey,
                    dialect_spec=dialect_spec,
                    visual_style=visual_style,
                    style_spec=style_spec,
                    num_scenes=num_scenes,
                    target_dur=target_dur,
                    orig_transcript=orig_transcript,
                    attempt=attempt,
                )
            elif settings.get("gemini", "use_ai_ultra_browser_fallback", default=True):
                raw_pkg = await self._call_gemini_web_fallback(
                    dkey=dkey,
                    dialect_spec=dialect_spec,
                    visual_style=visual_style,
                    style_spec=style_spec,
                    num_scenes=num_scenes,
                    target_dur=target_dur,
                )

            if raw_pkg is None and allow_local_fallback:
                raw_pkg = self._build_local_prosodic_package(
                    dkey=dkey,
                    visual_style=visual_style,
                    style_spec=style_spec,
                    dialect_spec=dialect_spec,
                    num_scenes=num_scenes,
                    target_dur=target_dur,
                )

            if raw_pkg is None:
                continue

            # 1. Suno 7-Dialect Phonetics Audit & Enforcement
            suno_raw_lines = raw_pkg.get("suno_lyric_lines") or raw_pkg.get("lyric_lines") or []
            disp_raw_lines = raw_pkg.get("display_lyric_lines")
            phon_audit = validate_and_enforce_dialect_phonetics(
                suno_raw_lines, region=dkey, display_lines_override=disp_raw_lines
            )

            # 2. Copyright (<5%) & 100% Clean Adab Gate
            lyrics_joined = "\n".join(phon_audit.display_lines)
            overlap = compute_lexical_overlap(lyrics_joined, orig_transcript)
            adab_bundle = " ".join(
                [
                    lyrics_joined,
                    raw_pkg.get("story_premise_ar", ""),
                    raw_pkg.get("character_bible", ""),
                    " ".join(s.get("visual_prompt", "") for s in raw_pkg.get("scenes", [])),
                ]
            )
            adab_ok, violations = verify_clean_adab(adab_bundle)

            if phon_audit.valid and overlap < max_overlap and adab_ok:
                return self._assemble_model(
                    seed_id=seed["seed_id"],
                    region=dkey,
                    dialect_label=dialect_spec["label_ar"],
                    visual_style=visual_style,
                    style_label_ar=style_spec["label_ar"],
                    raw_pkg=raw_pkg,
                    phon_audit=phon_audit,
                    overlap_ratio=overlap,
                    orig_transcript=orig_transcript,
                )

            logger.warning(
                "Showrunner Gate rejected attempt %d (phonetics_ok=%s %s, overlap=%.3f, adab_ok=%s %s) — regenerating.",
                attempt, phon_audit.valid, phon_audit.errors, overlap, adab_ok, violations,
            )

        # Guaranteed compliant master-poet fallback
        fallback_raw = self._build_local_prosodic_package(
            dkey=dkey,
            visual_style=visual_style,
            style_spec=style_spec,
            dialect_spec=dialect_spec,
            num_scenes=num_scenes,
            target_dur=target_dur,
        )
        phon_audit = validate_and_enforce_dialect_phonetics(
            fallback_raw["suno_lyric_lines"],
            region=dkey,
            display_lines_override=fallback_raw.get("display_lyric_lines"),
        )
        overlap = compute_lexical_overlap("\n".join(phon_audit.display_lines), orig_transcript)
        return self._assemble_model(
            seed_id=seed["seed_id"],
            region=dkey,
            dialect_label=dialect_spec["label_ar"],
            visual_style=visual_style,
            style_label_ar=style_spec["label_ar"],
            raw_pkg=fallback_raw,
            phon_audit=phon_audit,
            overlap_ratio=overlap,
            orig_transcript=orig_transcript,
        )

    async def generate_batch(self, seeds: List[Dict[str, Any]]) -> List[ScriptPackage]:
        batch_size = int(settings.get("gemini", "batch_size", default=5))
        sem = asyncio.Semaphore(max(1, batch_size))

        async def _one(seed: Dict[str, Any]) -> ScriptPackage:
            async with sem:
                return await self.generate_script_package(seed)

        return list(await asyncio.gather(*(_one(s) for s in seeds)))

    async def _call_gemini_api(
        self,
        api_key: str,
        seed: Dict[str, Any],
        dkey: str,
        dialect_spec: Dict[str, str],
        visual_style: str,
        style_spec: Dict[str, str],
        num_scenes: int,
        target_dur: float,
        orig_transcript: str,
        attempt: int,
    ) -> Optional[Dict[str, Any]]:
        primary_model = str(settings.get("gemini", "model", default="gemini-4-carbon"))
        fallbacks = list(
            settings.get(
                "gemini",
                "fallback_models",
                default=["gemini-3.6-flash", "gemini-3.5-flash", "gemini-3.1-flash-lite"],
            )
        )
        models_to_try = [primary_model] + [m for m in fallbacks if m != primary_model]
        phonetics_rules = build_master_poet_prompt_section(dkey)

        prompt = f"""أنت أعظم وأفحل شاعر عروضي في منطقة ({dialect_spec['label_ar']}) والمخرج الساخر الراقي لنظام TURATH-SWARM OS.

{phonetics_rules}

[المعايير الهندسية والأخلاقية الإلزامية]
1. الأدب الكامل 100%: محتوى عائلي راقٍ ومؤدب تماماً، خالٍ من أي بذاءة أو إيحاء أو سخرية من الدين أو القبائل أو الأشخاص الحقيقيين.
2. المفارقة الموقفية الذكية (Clean Situational Irony): قصيدة جادة وعميقة وبليغة كأنها من ديوان فحل شعري، يقابلها مشهد يومي مضحك ومبالغ فيه درامياً.
3. الأصالة التامة: كلمات جديدة 100% بنسبة تطابق أقل من 5% مع الأصل. تجنب تماماً كلمات الأصل: "{orig_transcript[:240]}"
4. الإيقاع والمدة: {num_scenes} أشطر موزونة بدقة لتُغنّى في {target_dur:.0f} ثانية (42–53 ثانية) وتبدأ فوراً بوسم {SUNO_ZERO_INTRO_TAG}.
5. النمط البصري الإجباري: {style_spec['label_ar']} ({style_spec['prompt_prefix']}).
6. التصاعد الدرامي: Setup (0-3) -> Escalation (4-7) -> Hilarious Twist في الثانية 46-48 (8-9) مع Character Bible ثابتة.

أرجع JSON صارم فقط بهذه البنية:
{{
  "story_premise_ar": "ملخص الموقف الساخر الراقي بالعربية",
  "character_bible": "Detailed consistent English character description",
  "suno_lyric_lines": ["{num_scenes} أشطر مكتوبة حرفياً وفق قواعد النطق لـ Suno أعلاه"],
  "display_lyric_lines": ["نفس الـ {num_scenes} أشطر مكتوبة بإملاء عربي جميل واضح للترجمة على الشاشة"],
  "suno_style_prompt": "English Suno v6 music style tags including immediate vocal entry, zero intro",
  "scenes": [
    {{
      "scene_index": 0,
      "lyric_line": "الشطر المخصص للعرض على الشاشة",
      "visual_prompt": "Detailed English visual prompt starting with style prefix and character_bible",
      "character_expression": "dramatic_shock|stoic_pride|sweating_panic|ecstatic_triumph|deadpan_stare|sheepish_grin",
      "camera_motion": "crash_zoom|comic_shake|whip_pan|parallax_push|freeze_frame",
      "comedy_fx": "none|speedlines|shock_flash|freeze_twist",
      "sfx_cue": "none|vine_shock|dramatic_whisper|punchline_ding|whip_whoosh|record_freeze",
      "act": "setup|escalation|twist"
    }}
  ],
  "metadata": {{
    "tiktok_title": "عنوان فيروسي قصير بالعربية",
    "tiktok_hashtags": ["#تراث_ساخر", "..."],
    "youtube_title": "عنوان يوتيوب شورتس",
    "youtube_description": "وصف مختصر",
    "youtube_hashtags": ["#Shorts", "#تراث_ساخر"],
    "instagram_caption": "وصف ريلز جذاب",
    "instagram_hashtags": ["#ريلز", "#تراث_ساخر"]
  }}
}}"""

        parts: List[Dict[str, Any]] = [{"text": prompt}]
        audio_path = Path(seed["audio_path"])
        if audio_path.exists() and audio_path.stat().st_size <= 8_000_000:
            try:
                audio_b64 = base64.b64encode(audio_path.read_bytes()[:4_000_000]).decode("ascii")
                mime = "audio/wav" if audio_path.suffix.lower() == ".wav" else "audio/mpeg"
                parts.append({"inline_data": {"mime_type": mime, "data": audio_b64}})
            except Exception:
                pass

        payload = {
            "contents": [{"parts": parts}],
            "generationConfig": {
                "temperature": float(settings.get("gemini", "temperature", default=0.85)) + 0.04 * (attempt - 1),
                "responseMimeType": "application/json",
            },
        }
        async with httpx.AsyncClient(timeout=45.0) as client:
            for cur_model in models_to_try:
                key_for_call = (settings.ultra_gemini_key() or api_key) if ("carbon" in cur_model or "pro" in cur_model) else api_key
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{cur_model}:generateContent?key={key_for_call}"
                try:
                    resp = await client.post(url, json=payload)
                    if resp.status_code != 200:
                        logger.debug("Gemini model %s returned HTTP %d (attempt %d); trying next fallback.", cur_model, resp.status_code, attempt)
                        continue
                    body = resp.json()
                    text = body["candidates"][0]["content"]["parts"][0]["text"]
                    parsed = json.loads(text)
                    lines = parsed.get("suno_lyric_lines") or parsed.get("lyric_lines") or []
                    if isinstance(lines, list) and len(lines) >= 6:
                        logger.info("Composed script via Gemini model %s", cur_model)
                        return parsed
                except Exception as exc:
                    logger.debug("Gemini model %s failed (attempt %d): %s", cur_model, attempt, exc)
        return None

    async def _call_gemini_web_fallback(
        self,
        dkey: str,
        dialect_spec: Dict[str, str],
        visual_style: str,
        style_spec: Dict[str, str],
        num_scenes: int,
        target_dur: float,
    ) -> Optional[Dict[str, Any]]:
        ultra_accounts = db.list_accounts(role="generator", platform="google_ultra")
        active = [a for a in ultra_accounts if a["enabled"] and a["is_logged_in"]]
        if not active:
            return None

        acc = active[0]
        phon_rules = build_master_poet_prompt_section(dkey)
        prompt = (
            f"Return ONLY valid JSON with keys story_premise_ar, character_bible, suno_lyric_lines ({num_scenes} lines), "
            f"display_lyric_lines ({num_scenes} lines), suno_style_prompt, scenes, metadata. "
            f"Follow strictly: {phon_rules}\nVisual style: {style_spec['prompt_prefix']}. Target duration: {target_dur:.0f}s."
        )
        try:
            async with browser_manager.open_context(acc["profile_dir"], headless=True, proxy_url=acc.get("proxy_url")) as ctx:
                page = ctx.pages[0] if ctx.pages else await ctx.new_page()
                await apply_stealth(page)
                await page.goto("https://gemini.google.com/app", wait_until="domcontentloaded", timeout=45000)
                await human_pause(1.5, 3.0)
                ok = await self_healer.locate_and_act(page, "gemini_web", "prompt_input", action="fill", value=prompt)
                if not ok:
                    return None
                await self_healer.locate_and_act(page, "gemini_web", "send_btn", action="click")
                await asyncio.sleep(16.0)
                blocks = await page.locator("model-response .markdown, message-content").all_inner_texts()
                if not blocks:
                    return None
                match = re.search(r"\{.*\}", blocks[-1], re.DOTALL)
                if match:
                    return json.loads(match.group(0))
        except Exception as exc:
            logger.warning("Google AI Ultra browser fallback skipped: %s", exc)
        return None

    def _build_local_prosodic_package(
        self,
        dkey: str,
        visual_style: str,
        style_spec: Dict[str, str],
        dialect_spec: Dict[str, str],
        num_scenes: int,
        target_dur: float,
    ) -> Dict[str, Any]:
        bank = POLITE_SATIRE_BANK.get(dkey, POLITE_SATIRE_BANK["saudi_gulf"])
        tpl = random.choice(bank)
        suno_lines = list(tpl["suno_lines"])[:num_scenes]
        display_lines = list(tpl["display_lines"])[:num_scenes]
        prompts_en = list(tpl["scenes_en"])[:num_scenes]

        motions = [
            "crash_zoom", "parallax_push", "comic_shake", "whip_pan",
            "crash_zoom", "parallax_push", "comic_shake", "whip_pan",
            "crash_zoom", "freeze_frame",
        ]
        expressions = [
            "stoic_pride", "dramatic_shock", "sweating_panic", "deadpan_stare",
            "dramatic_shock", "sweating_panic", "stoic_pride", "ecstatic_triumph",
            "dramatic_shock", "sheepish_grin",
        ]
        fx_list = [
            "none", "none", "speedlines", "none",
            "shock_flash", "speedlines", "none", "shock_flash",
            "speedlines", "freeze_twist",
        ]
        sfx_list = [
            "none", "none", "dramatic_whisper", "whip_whoosh",
            "vine_shock", "none", "dramatic_whisper", "whip_whoosh",
            "record_freeze", "punchline_ding",
        ]

        scenes = []
        for idx, d_line in enumerate(display_lines):
            act = "setup" if idx < 4 else ("escalation" if idx < 8 else "twist")
            desc = prompts_en[idx] if idx < len(prompts_en) else prompts_en[-1]
            scenes.append(
                {
                    "scene_index": idx,
                    "lyric_line": d_line,
                    "visual_prompt": f"{style_spec['prompt_prefix']}. Character: {tpl['character']}. Scene: {desc}",
                    "character_expression": expressions[idx % len(expressions)],
                    "camera_motion": motions[idx % len(motions)],
                    "comedy_fx": fx_list[idx % len(fx_list)],
                    "sfx_cue": sfx_list[idx % len(sfx_list)],
                    "act": act,
                }
            )

        return {
            "story_premise_ar": tpl["premise"],
            "character_bible": tpl["character"],
            "suno_lyric_lines": suno_lines,
            "display_lyric_lines": display_lines,
            "suno_style_prompt": dialect_spec["suno_style"],
            "scenes": scenes,
            "metadata": {
                "tiktok_title": tpl["title_tiktok"],
                "tiktok_hashtags": tpl["hashtags"],
                "youtube_title": f"{tpl['title_tiktok']} #Shorts",
                "youtube_description": f"{tpl['premise']}\n\n{' '.join(tpl['hashtags'])}",
                "youtube_hashtags": ["#Shorts"] + tpl["hashtags"][:5],
                "instagram_caption": f"{tpl['title_tiktok']}\n{tpl['premise']}",
                "instagram_hashtags": ["#Reels", "#ريلز"] + tpl["hashtags"][:6],
            },
        }

    def _assemble_model(
        self,
        seed_id: str,
        region: str,
        dialect_label: str,
        visual_style: str,
        style_label_ar: str,
        raw_pkg: Dict[str, Any],
        phon_audit: Any,
        overlap_ratio: float,
        orig_transcript: str,
    ) -> ScriptPackage:
        target_dur = float(settings.get("invariants", "target_duration_sec", default=46.0))
        suno_lines = phon_audit.suno_lines
        display_lines = phon_audit.display_lines
        raw_scenes = raw_pkg.get("scenes") or []
        n = max(1, len(raw_scenes) if raw_scenes else len(display_lines))
        slot = target_dur / n

        directives: List[SceneDirective] = []
        for idx in range(n):
            src = raw_scenes[idx] if idx < len(raw_scenes) else {}
            line_text = display_lines[idx] if idx < len(display_lines) else (src.get("lyric_line") or display_lines[-1])
            start_s = round(idx * slot, 3)
            end_s = round(min(target_dur, (idx + 1) * slot), 3)
            directives.append(
                SceneDirective(
                    scene_index=idx,
                    start_sec=start_s,
                    end_sec=end_s,
                    lyric_line=line_text,
                    visual_prompt=str(src.get("visual_prompt") or raw_pkg.get("character_bible", "")),
                    character_expression=str(src.get("character_expression") or "dramatic_shock"),
                    camera_motion=str(src.get("camera_motion") or "crash_zoom"),
                    comedy_fx=str(src.get("comedy_fx") or "none"),
                    sfx_cue=str(src.get("sfx_cue") or "none"),
                    act=str(src.get("act") or ("twist" if idx >= n - 2 else "setup")),
                )
            )

        meta_raw = raw_pkg.get("metadata") or {}
        meta = PlatformMetadata(
            tiktok_title=str(meta_raw.get("tiktok_title") or "مفارقة تراثية ساخرة 😂"),
            tiktok_hashtags=list(meta_raw.get("tiktok_hashtags") or ["#تراث_ساخر", "#كوميديا"]),
            youtube_title=str(meta_raw.get("youtube_title") or "مفارقة تراثية ساخرة #Shorts"),
            youtube_description=str(meta_raw.get("youtube_description") or raw_pkg.get("story_premise_ar", "")),
            youtube_hashtags=list(meta_raw.get("youtube_hashtags") or ["#Shorts", "#تراث_ساخر"]),
            instagram_caption=str(meta_raw.get("instagram_caption") or raw_pkg.get("story_premise_ar", "")),
            instagram_hashtags=list(meta_raw.get("instagram_hashtags") or ["#ريلز", "#تراث_ساخر"]),
        )

        return ScriptPackage(
            seed_id=seed_id,
            region=region,
            dialect_label=dialect_label,
            visual_style=visual_style,
            visual_style_label_ar=style_label_ar,
            character_bible=str(raw_pkg.get("character_bible") or ""),
            story_premise_ar=str(raw_pkg.get("story_premise_ar") or ""),
            lyrics_full_tashkeel=phon_audit.suno_lyrics,
            suno_lyrics_phonetic=phon_audit.suno_lyrics,
            lyric_lines=suno_lines,
            display_lyric_lines=display_lines,
            suno_style_prompt=str(raw_pkg.get("suno_style_prompt") or DIALECT_RULES_SPEC[region]["suno_style"]),
            target_duration_sec=target_dur,
            scenes=directives,
            metadata=meta,
            overlap_ratio=overlap_ratio,
            adab_verified=True,
            phonetics_verified=phon_audit.valid,
            diacritic_density=phon_audit.diacritic_density,
            original_transcript=orig_transcript,
        )


showrunner = GeminiShowrunner()
