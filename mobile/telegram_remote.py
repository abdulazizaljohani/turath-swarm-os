"""
Android Phone Zero-Touch Telegram Remote Controller (mobile/telegram_remote.py)
Allows controlling 100% of TURATH-SWARM OS directly from Telegram on an Android phone:
  - Start / Stop 24/7 FULL AUTOPILOT
  - Trigger instant video production & receive rendered 9:16 MP4 directly inside Telegram
  - Switch daily target (50 / 150 / 300), video mode (2.5D / Hybrid / Full AI / Turbo), trigger harvest
  - Receive instant alerts only when a login session expires + 1-tap cloud login link
Zero external telegram SDK required (pure async httpx long polling).
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

import httpx

from core.config import settings
from core.swarm_orchestrator import orchestrator
from crawler.heritage_harvester import harvester
from database.queue_db import db

logger = logging.getLogger("turath.telegram")


class TelegramMobileRemote:
    """Async Telegram Bot remote controller for zero-touch Android management."""

    def __init__(self) -> None:
        self._stop_event = asyncio.Event()
        self._task: Optional[asyncio.Task[Any]] = None
        self._offset = 0

    @property
    def token(self) -> str:
        return os.getenv("TELEGRAM_BOT_TOKEN", "").strip()

    @property
    def allowed_chats(self) -> Set[int]:
        raw = os.getenv("TELEGRAM_ALLOWED_CHAT_IDS", "").strip()
        ids: Set[int] = set()
        for part in raw.split(","):
            part = part.strip()
            if part.lstrip("-").isdigit():
                ids.add(int(part))
        return ids

    @property
    def is_configured(self) -> bool:
        return bool(self.token)

    def _api_url(self, method: str) -> str:
        return f"https://api.telegram.org/bot{self.token}/{method}"

    def _is_authorized(self, chat_id: int) -> bool:
        allowed = self.allowed_chats
        return (not allowed) or (chat_id in allowed)

    async def start(self) -> None:
        if not self.is_configured:
            logger.info("Telegram Android Remote inactive (set TELEGRAM_BOT_TOKEN in .env to enable).")
            return
        if self._task and not self._task.done():
            return
        self._stop_event.clear()
        self._task = asyncio.create_task(self._poll_loop(), name="telegram-remote")
        asyncio.create_task(self._announce_cloud_boot_link())
        logger.info("Telegram Android Mobile Remote started (long-polling active).")

    async def _announce_cloud_boot_link(self) -> None:
        """Wait briefly for Cloudflare HTTPS tunnel discovery and push the live Android App link to Telegram."""
        from core.cloud_security import discover_cloud_public_url

        await asyncio.sleep(6.0)
        pub_url = discover_cloud_public_url()
        if pub_url and self.allowed_chats:
            await self.broadcast_alert(
                f"☁️ <b>مصنع TURATH-SWARM OS يعمل الآن في السحابة 24/7!</b>\n"
                f"📱 افتح تطبيق المخرج على جوالك الأندرويد (HTTPS آمن):\n"
                f"{pub_url}\n\n"
                f"أرسل /start في أي وقت للتحكم الكامل أو المشاهدة والتعديل."
            )

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except Exception:
                pass
            self._task = None

    async def send_message(
        self,
        chat_id: int,
        text: str,
        reply_markup: Optional[Dict[str, Any]] = None,
    ) -> None:
        if not self.is_configured:
            return
        payload: Dict[str, Any] = {
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        if reply_markup:
            payload["reply_markup"] = reply_markup
        try:
            async with httpx.AsyncClient(timeout=20.0) as client:
                await client.post(self._api_url("sendMessage"), json=payload)
        except Exception as exc:
            logger.warning("Telegram sendMessage failed: %s", exc)

    async def broadcast_alert(self, text: str) -> None:
        """Push critical notification (e.g., expired session or Cloud URL) to user's Android phone."""
        for cid in self.allowed_chats:
            await self.send_message(cid, text)

    async def send_video_preview(
        self,
        video_path: Path,
        caption: str,
        reply_markup: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Send newly rendered 9:16 video preview directly to user's Telegram on Android."""
        if not self.is_configured or not video_path.exists():
            return
        if not settings.get("mobile", "telegram_send_preview_videos", default=True):
            return
        for cid in self.allowed_chats:
            try:
                data: Dict[str, str] = {
                    "chat_id": str(cid),
                    "caption": caption[:1000],
                    "parse_mode": "HTML",
                    "supports_streaming": "true",
                }
                if reply_markup:
                    data["reply_markup"] = json.dumps(reply_markup, ensure_ascii=False)
                async with httpx.AsyncClient(timeout=90.0) as client:
                    with video_path.open("rb") as fh:
                        await client.post(
                            self._api_url("sendVideo"),
                            data=data,
                            files={"video": (video_path.name, fh, "video/mp4")},
                        )
            except Exception as exc:
                logger.warning("Telegram sendVideo failed: %s", exc)

    async def send_director_video_card(
        self,
        job_id: str,
        video_path: Path,
        script: Any,
        grace_sec: int = 0,
    ) -> None:
        """Push a playable 9:16 video card with 1-tap Android Director override buttons."""
        from core.cloud_security import discover_cloud_public_url

        pub_url = discover_cloud_public_url()
        edit_link = f"{pub_url}/#studio={job_id}" if pub_url else ""
        status_note = (
            f"⏳ سينشر تلقائياً خلال <b>{grace_sec} ثانية</b> (إلا إذا أوقفته للتعديل)"
            if grace_sec > 0
            else "🚀 <b>ينشر تلقائياً ومباشرة الآن</b> (ويمكنك تعديله وإعادة إخراجه بأي وقت)"
        )
        caption = (
            f"🎬 <b>{script.metadata.tiktok_title}</b>\n"
            f"🌍 {script.dialect_label}\n"
            f"🎨 {script.visual_style_label_ar}\n"
            f"{status_note}"
        )
        kb_rows: List[List[Dict[str, Any]]] = [
            [
                {"text": "🚀 نشر فوري الآن", "callback_data": f"pubnow_{job_id}"},
                {"text": "✏️ إيقاف وتعديل", "callback_data": f"hold_{job_id}"},
            ],
            [{"text": "🗑️ إلغاء الفيديو", "callback_data": f"cancel_{job_id}"}],
        ]
        if edit_link:
            kb_rows.insert(1, [{"text": "📱 فتح محرر المخرج على جوالي ↗", "url": edit_link}])
        await self.send_video_preview(video_path, caption, reply_markup={"inline_keyboard": kb_rows})

    def _main_keyboard(self) -> Dict[str, Any]:
        from core.cloud_security import discover_cloud_public_url

        ap_label = "⏸️ إيقاف التشغيل الذاتي 24/7" if orchestrator.is_running else "🚀 تشغيل الذاتي الكامل 24/7"
        ap_cb = "ap_stop" if orchestrator.is_running else "ap_start"
        rows: List[List[Dict[str, Any]]] = [
            [{"text": ap_label, "callback_data": ap_cb}],
            [
                {"text": "🎬 إنتاج فيديو فوري", "callback_data": "run_one"},
                {"text": "📊 حالة السرب", "callback_data": "status"},
            ],
            [
                {"text": "⚡ نشر مباشر (0ث)", "callback_data": "grace_0"},
                {"text": "⏳ مهلة مراجعة 60ث", "callback_data": "grace_60"},
                {"text": "⏳ مهلة 3 دقائق", "callback_data": "grace_180"},
            ],
            [
                {"text": "🎯 هدف 50/يوم", "callback_data": "target_50"},
                {"text": "🎯 هدف 150/يوم", "callback_data": "target_150"},
                {"text": "🎯 هدف 300/يوم", "callback_data": "target_300"},
            ],
            [
                {"text": "💎 وضع 2.5D ($0)", "callback_data": "mode_zero_cost_25d"},
                {"text": "⚡ وضع هجين 5ث", "callback_data": "mode_hybrid_hook_25d"},
                {"text": "🔥 تيربو LTX-2", "callback_data": "mode_turbo_api"},
            ],
            [
                {"text": "🌾 جولة حصاد التراث", "callback_data": "harvest"},
                {"text": "🔐 رابط السحابة والدخول", "callback_data": "login_link"},
            ],
        ]
        pub_url = discover_cloud_public_url()
        if pub_url:
            rows.insert(0, [{"text": "📱 فتح استوديو المشاهدة والتعديل على جوالي ↗", "url": pub_url}])
        return {"inline_keyboard": rows}

    def _build_status_text(self) -> str:
        from core.cloud_security import discover_cloud_public_url

        counts = db.count_jobs_today()
        costs = db.get_cost_summary()
        target = settings.get("system", "daily_target_videos", default=150)
        mode = settings.get("production", "video_mode", default="hybrid_hook_25d")
        grace = int(settings.get("cloud", "publish_grace_window_sec", default=0))
        seeds = db.total_ready_seeds()
        pub_url = discover_cloud_public_url()
        state = "🟢 يعمل في السحابة 24/7 تلقائياً" if orchestrator.is_running else "🟡 متوقف مؤقتاً"
        grace_txt = "نشر مباشر فوري (0ث)" if grace == 0 else f"مهلة مراجعة {grace} ثانية قبل النشر التلقائي"
        return (
            f"<b>غرفة قيادة TURATH-SWARM OS السحابية</b>\n"
            f"━━━━━━━━━━━━━━\n"
            f"• الحالة: <b>{state}</b>\n"
            f"• أسلوب النشر: <b>{grace_txt}</b>\n"
            f"• المُنتَج اليوم: <b>{counts.get('produced_today', 0)} / {target}</b> فيديو\n"
            f"• المنشور اليوم: <b>{counts.get('published_today', 0)}</b>\n"
            f"• السرعة: <b>{db.count_produced_last_hour()} فيديو/ساعة</b>\n"
            f"• التكلفة اليوم: <b>${costs['today_usd']:.2f}</b>\n"
            f"• بنك التراث الجاهز: <b>{seeds} / 500</b> بذرة\n"
            f"• وضع الفيديو: <code>{mode}</code>\n"
            + (f"• رابط الاستوديو السحابي: {pub_url}" if pub_url else "")
        )

    async def _handle_action(self, chat_id: int, action: str) -> None:
        from core.cloud_security import discover_cloud_public_url
        from core.director_studio import director_studio

        if action in ("/start", "/status", "status"):
            await self.send_message(chat_id, self._build_status_text(), self._main_keyboard())
        elif action == "ap_start":
            await orchestrator.start()
            await self.send_message(chat_id, "✅ تم تفعيل <b>التشغيل الذاتي السحابي 24/7</b> — ينتج وينشر تلقائياً ولك كامل حرية التعديل!", self._main_keyboard())
        elif action == "ap_stop":
            await orchestrator.stop()
            await self.send_message(chat_id, "⏸️ تم إيقاف السرب مؤقتاً.", self._main_keyboard())
        elif action.startswith("grace_"):
            sec = int(action.split("_")[1])
            settings.update({"cloud": {"publish_grace_window_sec": sec}})
            label = "النشر المباشر الفوري بدون انتظار" if sec == 0 else f"مهلة مراجعة وتعديل {sec} ثانية قبل النشر التلقائي"
            await self.send_message(chat_id, f"⏱️ تم ضبط أسلوب النشر على: <b>{label}</b>.", self._main_keyboard())
        elif action.startswith("pubnow_"):
            jid = action[len("pubnow_") :]
            try:
                await director_studio.publish_now(jid)
                await self.send_message(chat_id, f"🚀 تم إطلاق النشر الفوري للفيديو <code>{jid}</code> على تيك توك ← شورتس ← ريلز!")
            except Exception as exc:
                await self.send_message(chat_id, f"⚠️ تعذر النشر الفوري لـ {jid}: {exc}")
        elif action.startswith("hold_"):
            jid = action[len("hold_") :]
            db.set_director_hold(jid, True)
            pub_url = discover_cloud_public_url()
            link_line = f"\n📱 افتح محرر المخرج الآن:\n{pub_url}/#studio={jid}" if pub_url else "\n📱 افتح تبويب (الاستوديو والتعديل) في تطبيق الأندرويد."
            await self.send_message(chat_id, f"✏️ تم إيقاف نشر <code>{jid}</code> مؤقتاً لتعديلك (وباقي السرب مستمر 24/7).{link_line}")
        elif action.startswith("cancel_"):
            jid = action[len("cancel_") :]
            director_studio.cancel_job(jid)
            await self.send_message(chat_id, f"🗑️ تم إلغاء الفيديو <code>{jid}</code> ولن يتم نشره.")
        elif action.startswith("target_"):
            val = int(action.split("_")[1])
            settings.update({"system": {"daily_target_videos": val}})
            await self.send_message(chat_id, f"🎯 تم ضبط الهدف اليومي على <b>{val} فيديو/يوم</b>.", self._main_keyboard())
        elif action.startswith("mode_"):
            m = action[len("mode_") :]
            settings.update({"production": {"video_mode": m}})
            await self.send_message(chat_id, f"🎨 تم التبديل إلى وضع الإنتاج: <code>{m}</code>.", self._main_keyboard())
        elif action == "harvest":
            asyncio.create_task(harvester.harvest_round(max_queries_per_round=4))
            await self.send_message(chat_id, "🌾 تم إطلاق جولة حصاد التراث في الخلفية عبر المناطق السبع.", self._main_keyboard())
        elif action == "login_link":
            pub_url = discover_cloud_public_url()
            novnc = os.getenv("NOVNC_LOGIN_URL", "").strip() or str(settings.get("mobile", "novnc_login_url", default=""))
            port = settings.get("system", "dashboard_port", default=8080)
            msg = (
                f"☁️ <b>روابط استوديو السحابة لجوالك الأندرويد:</b>\n"
                f"• تطبيق الأندرويد (المشاهدة والتعديل): {pub_url or f'http://YOUR_SERVER_IP:{port}'}\n"
                + (f"• شاشة تسجيل الدخول السحابية (noVNC): {novnc}" if novnc else "• شاشة تسجيل الدخول مرة واحدة: المنفذ <code>6080/vnc.html</code>")
            )
            await self.send_message(chat_id, msg, self._main_keyboard())
        elif action == "run_one":
            seed = db.pop_next_seed()
            if not seed:
                await self.send_message(chat_id, "⚠️ بنك التراث فارغ حالياً — جاري إطلاق حصاد سريع أولاً...", self._main_keyboard())
                asyncio.create_task(harvester.harvest_round(max_queries_per_round=4))
                return
            jid = db.enqueue_job(
                seed_id=seed["seed_id"],
                region=seed["region"],
                visual_style="",
                video_mode=str(settings.get("production", "video_mode", default="hybrid_hook_25d")),
                priority=1,
            )
            job = db.get_job(jid)
            await self.send_message(chat_id, f"🎬 جاري إنتاج الفيديو <code>{jid}</code> بلهجة ({seed['region']}) — سيصلك هنا فور اكتماله!")
            if job:
                asyncio.create_task(orchestrator.execute_single_job(job, worker_id="telegram-instant"))

    async def _poll_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                async with httpx.AsyncClient(timeout=40.0) as client:
                    resp = await client.get(
                        self._api_url("getUpdates"),
                        params={"offset": self._offset, "timeout": 25},
                    )
                    if resp.status_code != 200:
                        await asyncio.sleep(4.0)
                        continue
                    updates = resp.json().get("result") or []
                    for upd in updates:
                        self._offset = int(upd["update_id"]) + 1
                        if "message" in upd:
                            msg = upd["message"]
                            cid = int(msg["chat"]["id"])
                            if not self._is_authorized(cid):
                                continue
                            txt = str(msg.get("text") or "").strip()
                            if txt.startswith("/"):
                                await self._handle_action(cid, txt.split()[0].lower())
                        elif "callback_query" in upd:
                            cb = upd["callback_query"]
                            cid = int(cb["message"]["chat"]["id"])
                            if not self._is_authorized(cid):
                                continue
                            await client.post(self._api_url("answerCallbackQuery"), json={"callback_query_id": cb["id"]})
                            await self._handle_action(cid, str(cb.get("data") or ""))
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.debug("Telegram poll cycle retry: %s", exc)
                await asyncio.sleep(5.0)


telegram_remote = TelegramMobileRemote()
