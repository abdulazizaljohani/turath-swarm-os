# دليل التشغيل 100% عبر GitHub بصفر مساحة تخزين (Zero-Storage Serverless)

يعمل **TURATH-SWARM OS** بالكامل عبر **GitHub Actions + GitHub Pages** بدون شراء خادم، وبدون استهلاك مساحة التخزين نهائياً:

1. يعمل السرب تلقائياً كل **30 دقيقة 24/7** (أو بأي لحظة من جوالك الأندرويد).
2. يُنتج الفيديوهات باللهجات العربية السبع وقواعد النطق الصارمة لـ Suno v6 (`[start with singer, no music intro]` + `گ`/`چ`/التسكين/`ه` أو تشكيل كامل للفصحى).
3. ينشر بالترتيب الصارم:
   - **1. تيك توك (TikTok — الأولوية #1)**
   - **2. يوتيوب Shorts (YouTube Shorts — #2)**
   - **3. إنستغرام Reels (Instagram Reels — #3)**
4. **يحذف كل ملفات الفيديو والصوت والصور والمشاهد فوراً (`0.0 MB` تبقى على GitHub)** ولا يحفظ سوى ملف نصي صغير جداً `< 50 KB` في `state/ledger.json` يحتوي على البصمات الصوتية (لمنع التكرار للأبد) وروابط المنشورات الحية فقط!

---

## مفاتيح الربط لمرة واحدة فقط (`Settings → Secrets and variables → Actions`)

> جميع الـ Secrets مشفّرة بالكامل داخل GitHub ولا يمكن لأي شخص رؤيتها حتى لو كان المستودع Public (المستودع العام يمنحك **دقائق GitHub Actions مجانية غير محدودة**!).

| اسم الـ Secret | الغرض | ملاحظات |
|---|---|---|
| `GEMINI_API_KEYS` | تأليف الشعر العروضي باللهجات السبع + الإخراج الساخر | يمكنك وضع عدة مفاتيح مفصولة بفاصلة |
| `TIKTOK_ACCESS_TOKEN` *(أو `TIKTOK_COOKIES_JSON`)* | النشر المباشر على **تيك توك (#1)** | API v2 الرسمي هو الأثبت على GitHub |
| `YOUTUBE_CLIENT_ID` + `YOUTUBE_CLIENT_SECRET` + `YOUTUBE_REFRESH_TOKEN` *(أو `YOUTUBE_COOKIES_JSON`)* | النشر المباشر على **يوتيوب Shorts (#2)** | YouTube Data API v3 الرسمي بدون كابتشا |
| `IG_ACCESS_TOKEN` + `IG_USER_ID` *(أو `INSTAGRAM_COOKIES_JSON`)* | النشر المباشر على **إنستغرام Reels (#3)** | Meta Graph API الرسمي مع حذف فوري للملف المؤقت |
| `SUNO_COOKIES_JSON` *(و/أو `FAL_KEY`)* | توليد الصوت (Suno v6 / ACE-Step / DiffRhythm) | `FAL_KEY` يدعم أيضاً LTX-2 فائق الرخص |
| `TELEGRAM_BOT_TOKEN` + `TELEGRAM_ALLOWED_CHAT_IDS` | إرسال معاينة الفيديو وروابط النشر مباشرة لجوالك الأندرويد | اختياري وموصى به جداً |
| `PUBLISHER_PROXY_URL` | Proxy سكني (اختياري فقط عند استخدام Cookies بدل Official API) | مثال: `http://user:pass@ip:port` |

---

## التحكم والمشاهدة والتعديل من جوالك الأندرويد عبر GitHub Pages (مجاني 100%)
1. من إعدادات المستودع على GitHub افتح **Settings → Pages → Source: GitHub Actions**.
2. سيتم نشر تطبيق الأندرويد المجاني تلقائياً على:
   `https://<اسم-حسابك>.github.io/<اسم-المستودع>/`
3. افتحه في **Chrome على جوالك الأندرويد** واضغط **إضافة إلى الشاشة الرئيسية** — لتتابع الإحصائيات وروابط تيك توك ويوتيوب وإنستغرام، وتطلق دفعات فورية أو تكتب عنواناً أو كلمات مخصصة متى شئت!
