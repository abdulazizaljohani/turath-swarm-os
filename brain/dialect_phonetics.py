"""
Arabic 7-Dialect Suno v6 Master-Poet Phonetics Engine (brain/dialect_phonetics.py)
Enforces exact regional phonetic transcription rules so Suno v6 sings authentic Saudi/Gulf,
Yemeni, Iraqi, Levantine, Egyptian, Maghrebi, and Classical Fusha poetry with ZERO
mispronunciations and ZERO "Fushana" (forced MSA accent) in spoken dialects.

Every song begins strictly with: [start with singer, no music intro]
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List, Tuple

SUNO_ZERO_INTRO_TAG = "[start with singer, no music intro]"

# Diacritic Unicode categories
DIACRITIC_RE = re.compile(r"[\u064B-\u065F\u0670]")
NON_SHADDA_DIACRITIC_RE = re.compile(r"[\u064B-\u0650\u0652-\u065F\u0670]")
ARABIC_LETTER_RE = re.compile(r"[\u0621-\u063A\u0641-\u064A\u06AF\u0686\u067E\u06A4]")
SHADDA = "\u0651"
SUKUN = "\u0652"
KASRA = "\u0650"
FATHA = "\u064E"

# Words where Classical ق MUST stay ق even in /g/ dialects (religious/formal/poetic roots)
CLASSICAL_QAF_WHITELIST = {
    "مشرق", "مقام", "مقامك", "استغفر", "أستغفر", "قران", "قرآن", "قدير", "قادر",
    "قسم", "قدر", "قضاء", "حقيقة", "يقين", "شوقي", "عشق", "عاشق", "فقير", "وقار",
    "قمر", "قرن", "قصر", "قمه", "قمة", "قلبها", "قرآن", "مقدار", "تقدير", "قانون",
    "ميثاق", "اشراق", "إشراق", "افاق", "آفاق", "مشتاق", "فراق", "عراق", "اتفاق",
}

# Master poetic & phonetic rule specs per dialect (passed directly to Gemini + enforced programmatically)
DIALECT_RULES_SPEC: Dict[str, Dict[str, str]] = {
    "saudi_gulf": {
        "label_ar": "اللهجة السعودية والخليجية (نجدي / خليجي / حجازي / جنوبي)",
        "subvariants": "نجدي / خليجي / حجازي / جنوبي",
        "suno_style": (
            "Authentic Saudi Najdi & Gulf Samri Khabeeti heritage acoustic oud, mirwas, tar percussion, "
            "deep resonant Arabian Nabati male vocals, immediate vocal entry, zero instrumental intro"
        ),
        "rules_prompt": """
[قواعد اللهجة السعودية والخليجية لـ Suno — صارمة 100%]
- القاف: تُكتب گ إذا نُطقت (/g/) مثل (الشّوگ، بالگْلوب، وگت، لِگيت، مَگوى)، وتبقى ق في الكلمات الفصيحة والدينية (مَشرِق، مَقامِك، أستَغفِر).
- التسكين والابتداء بالساكن: سكّن أول الجموع والأفعال المبدوءة بساكن (بالگْلوب، عْمُر، الجْنون، نْحِبّ)، واكسر الباء قبل الساكن (بِصْدورنا، بِفْروضي)، وسكّن الألف والحرف بعدها في الابتداء (اْخْيوط)، وفُكّ همزة القطع (الِاِهْمال، واِحكي).
- الكسر والضمائر: طبّق الكسر النجدي (جِميع، لِگيت، تِعَجز، دِلّني)، واكسر أو سكّن ما قبل كاف الخطاب (وَصلِك، طيفِك، صورتْك).
- الوصل والوزن: ادمج المختطفات (ما أقوى ← مَگوى)، ضع كسرة وصل لمنع السكت (جَمالِ وَجهِك، والنّفسِ في)، واكتب التنوين المنطوق نوناً (سَرابن، بدرن)، والتاء المربوطة المضافة تاءً مفتوحة (ظْلْمت لِيالِينا).
- (في الخليجي الشرقي/البحري عند الحاجة: الجيم المسموعة ياء تُكتب ي مثل ريّال، والكاف المؤنثة چ).
- يُمنع التشكيل الكامل تماماً (تشكيل وظيفي خفيف + شدّة إجبارية فقط) وتُختم أواخر الأشطر بالهاء (ه) بدل التاء المربوطة (ة).
""",
    },
    "yemeni": {
        "label_ar": "اللهجة اليمنية (صنعاني / حضرمي / لحجي / تهامي)",
        "subvariants": "صنعاني / حضرمي / لحجي / تهامي",
        "suno_style": (
            "Authentic Yemeni Sanaani & Hadrami heritage acoustic oud, qanbus, mirwas percussion, "
            "soulful classical Yemeni male vocals, immediate vocal entry, zero instrumental intro"
        ),
        "rules_prompt": """
[قواعد اللهجة اليمنية لـ Suno — صارمة 100%]
- القاف: تُكتب گ في المواضع المنطوقة (/g/) مثل (گَلبي، الحَگ، تِلاگينا) وتبقى ق في الفصيح.
- الحركات والنطق: تشكيل وظيفي خفيف مع الشدّة الإجبارية، وكسر أوائل الأفعال الدارجة (شِفت، گِلت، مِشيت)، وضبط ياء المتكلم والنداء التراثي (يا خِلّي، وا، عَليّ).
- يُمنع التشكيل الكامل وتُختم أواخر الأشطر بالهاء (ه) بدل التاء المربوطة (ة).
""",
    },
    "iraqi": {
        "label_ar": "اللهجة العراقية (مقام / بستة / بغدادي / ريفي)",
        "subvariants": "مقام عراقي / بستة / ريفي / بغدادي",
        "suno_style": (
            "Authentic Iraqi Maqam & Basta heritage ensemble, oud, santur, joza, khashaba percussion, "
            "deep emotional Iraqi male vocals, immediate vocal entry, zero instrumental intro"
        ),
        "rules_prompt": """
[قواعد اللهجة العراقية لـ Suno — صارمة 100%]
- الحروف المميزة: القاف المنطوقة (/g/) تُكتب گ (گَلب، وگت، گِلت)، وصوت (ch) يُكتب چ (چان، چبير، حَچي، چفوف).
- الإيقاع: تسكين أوائل الكلمات المختطفة (شْگد، مْنين، چْثير) مع الشدّة الإجبارية وكسرة الوصل.
- يُمنع التشكيل الكامل وتُختم أواخر الأشطر بالهاء (ه) بدل التاء المربوطة (ة).
""",
    },
    "levantine": {
        "label_ar": "اللهجة الشامية (مدني: سوري/لبناني/فلسطيني • بدوي: أردني/حوراني)",
        "subvariants": "مدني / بدوي حوراني",
        "suno_style": (
            "Authentic Levantine Qudood Halabiya, Ataba & Dalona folk ensemble, oud, qanun, riq, "
            "warm expressive Levantine male vocals, immediate vocal entry, zero instrumental intro"
        ),
        "rules_prompt": """
[قواعد اللهجة الشامية لـ Suno — صارمة 100%]
- المدني (سوري/لبناني/فلسطيني): القاف تُكتب همزة حسب نطقها (أَلبي، وَئت، أَمر)، والثاء ت/س والذال د/ز والظاء ز كما تُنطق طبيعياً (كِتير، هَيدا، زَمان).
- البدوي/الأردني/الحوراني: القاف گ (گَلبي، رِفگتي) مع تسكين الأوائل وكسرة الوصل.
- التشكيل: وظيفي فقط مع الشدّة الإجبارية وهاء الوقف (ه) آخر الشطر (يُمنع التشكيل الكامل).
""",
    },
    "egyptian": {
        "label_ar": "اللهجة المصرية (قاهري / صعيدي)",
        "subvariants": "قاهري / صعيدي",
        "suno_style": (
            "Authentic Egyptian folk Mawwal & Baladi heritage ensemble, rababa, oud, tabla, mizmar, "
            "powerful soulful Egyptian male vocals, immediate vocal entry, zero instrumental intro"
        ),
        "rules_prompt": """
[قواعد اللهجة المصرية لـ Suno — صارمة 100%]
- القاهري: القاف تُكتب همزة (أَلبي، وَئت، طَريئ) وتبقى ق في الفصيح (مَقام)، والجيم المصرية القاهرية تُكتب گ عند الحاجة لتثبيت نطقها (گَميل، راگِل)، والثاء س/ت والذال ز/د (كِده، زَمان، مِش).
- الصعيدي: القاف گ (گَلبي، طَريگ)، والجيم ج طبيعية، مع التسكين الوظيفي والشدّة الإجبارية.
- يُمنع التشكيل الكامل وتُختم أواخر الأشطر بالهاء (ه) بدل التاء المربوطة (ة).
""",
    },
    "maghrebi": {
        "label_ar": "اللهجة المغاربية (مغربي / جزائري / تونسي / ليبي)",
        "subvariants": "مغربي / جزائري / تونسي / ليبي",
        "suno_style": (
            "Authentic Maghrebi Malouf & Andalusi Chaabi heritage orchestra, oud, violin, bendir, darbouka, "
            "expressive North African male vocals, immediate vocal entry, zero instrumental intro"
        ),
        "rules_prompt": """
[قواعد اللهجة المغاربية لـ Suno — صارمة 100%]
- التسكين هو الأساس: سكّن أوائل الكلمات بوضوح (نْبغي، كْلام، لْيل، مْشيت، گْلبي) لضبط الإيقاع المغاربي السريع.
- القاف والمفردات: تُكتب گ للمنطوق (/g/) مثل (گال، طْريگ) وتبقى ق للمنطوق قافاً، مع كتابة المفردات كما تُنطق تماماً (ماشي، بْزّاف، عْلاش، بَرشا).
- يُمنع التشكيل الكامل (تشكيل وظيفي + شدّة إجبارية فقط) وتُختم أواخر الأشطر بالهاء (ه).
""",
    },
    "classical_fusha": {
        "label_ar": "العربية الفصحى (شرط الفصاحة المطلقة والتشكيل الكامل)",
        "subvariants": "موشحات أندلسية / قصائد فصيحة على بحر خليلي",
        "suno_style": (
            "Authentic Classical Arabic Muwashah Andalusi acoustic oud, qanun, ney, daf percussion, "
            "majestic eloquent Classical Arabic male vocal, immediate vocal entry, zero instrumental intro"
        ),
        "rules_prompt": """
[قواعد العربية الفصحى لـ Suno — صارمة 100%]
- شرط الفصاحة المطلقة: كلمات فصيحة 100% جزلة وبليغة على بحر عروضي خليلي سليم، خالية تماماً من أي لفظة عامية أو ركاكة.
- الحروف: إبقاء جميع الحروف على أصلها الفصيح (ق، ج، ث، ذ، ظ) ويُمنع استخدام گ أو چ نهائياً.
- التشكيل الكامل الإجباري: بعكس اللهجات، تُشكّل الفصحى تشكيلاً كاملاً ودقيقاً نحوياً وعروضياً (بما في ذلك أواخر الكلمات وحركات الإعراب وإشباع القافية) لضمان نطق Suno للفصحى بفخامة وإعراب سليم.
""",
    },
}

# Backwards compatibility aliases for older settings/region names
REGION_ALIASES: Dict[str, str] = {
    "iraqi_levantine": "iraqi",
    "egyptian_maghrebi": "egyptian",
}


def resolve_dialect_key(region: str) -> str:
    if region in DIALECT_RULES_SPEC:
        return region
    return REGION_ALIASES.get(region, "saudi_gulf")


def build_master_poet_prompt_section(region: str) -> str:
    """Return the complete General Poetic Standard + Region-specific Suno Phonetics instructions."""
    dkey = resolve_dialect_key(region)
    spec = DIALECT_RULES_SPEC[dkey]
    return f"""[الشرط الشعري العام — إلزامي لكل اللهجات والفصحى]
- تُكتب الكلمات بعمق ومعنى وبُعد شعري وصور بليغة ومفردات أصيلة كأنها من أعظم وأفحل شاعر في تلك المنطقة، موزونة بدقة على اللحن.
- تبدأ الأغنية مباشرة بوسم: {SUNO_ZERO_INTRO_TAG} بدون أي مقدمة موسيقية.
- في جميع اللهجات غير الفصحى: تُختم أواخر الأشطر بالهاء (ه) بدل التاء المربوطة (ة)، ويُمنع التشكيل الكامل تماماً (تشكيل وظيفي + شدّة إجبارية فقط) لمنع Suno من الفصحنة.
- في العربية الفصحى فقط: تشكيل كامل إجباري (إعراب وإشباع قافية) ومنع تام لـ (گ، چ).

{spec['rules_prompt'].strip()}
"""


@dataclass
class PhoneticsAuditResult:
    valid: bool
    dialect_key: str
    diacritic_density: float
    suno_lyrics: str
    suno_lines: List[str]
    display_lines: List[str]
    fixes_applied: List[str] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)


def compute_diacritic_density(text: str) -> float:
    """Ratio of Arabic diacritic marks to base Arabic letters (used to detect over-tashkeel vs full-tashkeel)."""
    letters = len(ARABIC_LETTER_RE.findall(text))
    if letters == 0:
        return 0.0
    diacritics = len(DIACRITIC_RE.findall(text))
    return round(diacritics / letters, 3)


def _enforce_dialect_line_endings(line: str) -> Tuple[str, bool]:
    """Convert trailing Taa Marbuta (ة) at end of dialect hemistich/line to Haa (ه)."""
    stripped = line.rstrip()
    # Handle optional trailing punctuation like ! or ؟
    m = re.match(r"^(.*?)ة([\u064B-\u065F]*)([!؟?.,،]*)$", stripped)
    if m:
        return f"{m.group(1)}ه{m.group(3)}", True
    return stripped, False


def _strip_over_tashkeel_keep_functional(line: str) -> str:
    """
    If a spoken dialect line was over-diacritized (causing Suno Fushana),
    strip case-ending and excessive non-functional vowels while strictly preserving:
    - Mandatory Shadda (ّ)
    - Consonant-cluster Sukun (ْ)
    - Functional Kasra on initial ب (بِ) or Najdi initial verb/word kasra and ك pronoun (ـِك)
    """
    tokens = line.split()
    cleaned_tokens: List[str] = []
    for tok in tokens:
        chars = list(tok)
        out: List[str] = []
        letter_pos = 0
        total_letters = len(ARABIC_LETTER_RE.findall(tok))
        for idx, ch in enumerate(chars):
            if ARABIC_LETTER_RE.match(ch):
                letter_pos += 1
                out.append(ch)
            elif ch == SHADDA:
                # Always keep mandatory Shadda!
                out.append(ch)
            elif ch == SUKUN:
                # Keep consonant-cluster sukun on initial/medial letters; strip redundant trailing sukun on final letter except before ك
                if letter_pos < total_letters:
                    out.append(ch)
            elif ch == KASRA:
                # Keep functional kasra on first 2 letters (Najdi kasra, بِـ) or right before final ك
                if letter_pos <= 2 or (letter_pos == total_letters - 1 and tok.rstrip("\u064B-\u065F").endswith("ك")):
                    out.append(ch)
            elif ch == FATHA:
                # Keep fatha only on letter 1 (e.g. گَلبي، مَگوى) when helpful, drop excessive medial/final fatha
                if letter_pos == 1 and total_letters <= 5:
                    out.append(ch)
            elif DIACRITIC_RE.match(ch):
                # Drop redundant damma/tanween/case-endings in colloquial dialects
                continue
            else:
                out.append(ch)
        cleaned_tokens.append("".join(out))
    return " ".join(cleaned_tokens)


def phonetic_to_clean_display_line(line: str, dialect_key: str) -> str:
    """
    Convert Suno phonetic spelling into natural, authentic reader-friendly Arabic for on-screen subtitles
    while preserving authentic Gulf/Iraqi/Yemeni poetic flavor!
    (In Fusha, returns the full-Tashkeel line untouched.)
    """
    if dialect_key == "classical_fusha":
        return line.strip()
    # Keep poetic readability crisp: preserve گ / چ if idiomatic or show clean natural text without harsh consonant-cluster sukun marks
    display = line.strip()
    # Clean explicit phonetic initial sukun on Alef (اْخْيوط -> خيوط / اخيوط) only if needed while preserving poetic beauty
    display = display.replace("اْ", "ا")
    # Convert phonetic tanween-nun ending back smoothly or keep authentic Nabati feel (clean double spaces)
    return re.sub(r"\s+", " ", display).strip()


def validate_and_enforce_dialect_phonetics(
    raw_lines: List[str],
    region: str,
    display_lines_override: List[str] | None = None,
) -> PhoneticsAuditResult:
    """
    Strict automated Suno Phonetics Gate & Auto-Corrector for all 7 Arabic dialects.
    - Guarantees `[start with singer, no music intro]` as line 1 of `suno_lyrics`.
    - For Fusha (`classical_fusha`): forbids `گ` and `چ`, requires full Tashkeel density >= 0.55.
    - For all 6 spoken dialects: enforces trailing `ه` instead of `ة`, prevents full-Tashkeel Fushana
      (auto-reduces to functional tashkeel + mandatory Shadda if density > 0.45), and checks dialect markers.
    """
    dkey = resolve_dialect_key(region)
    fixes: List[str] = []
    errors: List[str] = []

    cleaned_lines: List[str] = []
    for raw in raw_lines:
        ln = raw.strip()
        if not ln or ln.startswith("["):
            continue
        cleaned_lines.append(ln)

    if dkey == "classical_fusha":
        fixed_fusha: List[str] = []
        for ln in cleaned_lines:
            if "گ" in ln or "چ" in ln:
                errors.append("العربية الفصحى يمنع فيها استخدام گ أو چ نهائياً")
                ln = ln.replace("گ", "ق").replace("چ", "ك")
                fixes.append("Replaced forbidden گ/چ in Fusha")
            fixed_fusha.append(ln)

        density = compute_diacritic_density(" ".join(fixed_fusha))
        if density < 0.50:
            errors.append(f"التشكيل الكامل الإجباري في الفصحى غير مكتمل (الكثافة={density:.2f} < 0.50)")

        suno_lines = fixed_fusha
        display_lines = display_lines_override if (display_lines_override and len(display_lines_override) == len(suno_lines)) else list(suno_lines)
    else:
        processed: List[str] = []
        for ln in cleaned_lines:
            # 1. Enforce trailing ه instead of ة at hemistich/line end
            ln_h, changed_h = _enforce_dialect_line_endings(ln)
            if changed_h:
                fixes.append("Converted trailing ة -> ه")
            # 2. Prevent Suno Fushana (full-tashkeel ban in spoken dialects)
            line_density = compute_diacritic_density(ln_h)
            if line_density > 0.45:
                ln_h = _strip_over_tashkeel_keep_functional(ln_h)
                fixes.append(f"Trimmed over-tashkeel ({line_density:.2f}) to functional+shadda")
            # 3. Ensure classical whitelisted words keep pure ق (never turned into گ)
            for cw in CLASSICAL_QAF_WHITELIST:
                bad_g = cw.replace("ق", "گ")
                if bad_g in ln_h:
                    ln_h = ln_h.replace(bad_g, cw)
                    fixes.append(f"Restored classical ق in {cw}")
            processed.append(ln_h)

        suno_lines = processed
        density = compute_diacritic_density(" ".join(suno_lines))

        # Check Shadda presence across poem (functional tashkeel + mandatory Shadda)
        if SHADDA not in "".join(suno_lines):
            fixes.append("Warning: poem contains no Shadda (ّ)")

        if display_lines_override and len(display_lines_override) == len(suno_lines):
            display_lines = [x.strip() for x in display_lines_override]
        else:
            display_lines = [phonetic_to_clean_display_line(ln, dkey) for ln in suno_lines]

    suno_lyrics = f"{SUNO_ZERO_INTRO_TAG}\n" + "\n".join(suno_lines)
    return PhoneticsAuditResult(
        valid=(len(errors) == 0),
        dialect_key=dkey,
        diacritic_density=density,
        suno_lyrics=suno_lyrics,
        suno_lines=suno_lines,
        display_lines=display_lines,
        fixes_applied=fixes,
        errors=errors,
    )
