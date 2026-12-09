"""
Mobile-Only HTTPS Remote Browser Login Bridge & Telegram Controller (mobile/login_bridge.py)
Designed 100% for Android Chrome portrait screen:
  - Streams an interactive 430x760 Google Chrome session over HTTPS/WebSocket
  - Handles 2FA / OTP / login approvals inline on the same screen
  - Auto-captures Playwright storage_state (cookies + localStorage) and encrypts directly
    into GitHub Actions Secrets via `gh secret set` (zero plaintext passwords saved)
  - Syncs non-secret boolean connection status into `state/accounts_status.json` for GitHub Pages
  - Runs the Telegram Bot (@musicsunobotvideobot) inline controller for chat 486526460
"""
from __future__ import annotations

import asyncio
import base64
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import urllib.parse
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse
import httpx
from pydantic import BaseModel

from core.session_manager import DESKTOP_CHROME_UA, sync_storage_state_to_github_secret

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("turath.login_bridge")

REPO_ROOT = Path(__file__).resolve().parent.parent
STATUS_PATH = REPO_ROOT / "state" / "accounts_status.json"
REPO_SLUG = "abdulazizaljohani/turath-swarm-os"
WORKFLOW_FILE = "turath_swarm_autopilot.yml"

BRIDGE_KEY_PATH = Path("/tmp/turath_bridge_secret.txt")
BRIDGE_URL_PATH = Path("/tmp/turath_bridge_url.txt")
PROFILES_DIR = Path("/tmp/turath_bridge_profiles")
PROFILES_DIR.mkdir(parents=True, exist_ok=True)

BRIDGE_COOKIE = "turath_bridge_auth"
VIEWPORT_W = 430
VIEWPORT_H = 760

ACCOUNTS: Dict[str, Dict[str, str]] = {
    "suno": {
        "id": "suno",
        "label": "Suno",
        "handle": "@commandingtechnology791",
        "secret": "SUNO_COOKIES_JSON",
        "url": "https://suno.com/create",
    },
    "tiktok": {
        "id": "tiktok",
        "label": "TikTok",
        "handle": "@azizalsaleem",
        "secret": "TIKTOK_COOKIES_JSON",
        "url": "https://www.tiktok.com/login",
    },
    "youtube": {
        "id": "youtube",
        "label": "YouTube",
        "handle": "@aljohani_studio",
        "secret": "YOUTUBE_COOKIES_JSON",
        "url": "https://accounts.google.com/ServiceLogin?service=youtube&uilel=3&passive=true&continue=https%3A%2F%2Fstudio.youtube.com",
    },
    "instagram": {
        "id": "instagram",
        "label": "Instagram",
        "handle": "@abdulaziz_aljohani1",
        "secret": "INSTAGRAM_COOKIES_JSON",
        "url": "https://www.instagram.com/accounts/login/",
    },
}


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _load_or_create_bridge_key() -> str:
    if BRIDGE_KEY_PATH.exists():
        val = BRIDGE_KEY_PATH.read_text(encoding="utf-8").strip()
        if len(val) >= 16:
            return val
    val = secrets.token_urlsafe(18)
    BRIDGE_KEY_PATH.write_text(val, encoding="utf-8")
    os.chmod(BRIDGE_KEY_PATH, 0o600)
    return val


BRIDGE_KEY = _load_or_create_bridge_key()


def get_public_bridge_url() -> str:
    env_url = os.getenv("PUBLIC_BRIDGE_URL", "").strip()
    if env_url.startswith("https://"):
        return env_url.rstrip("/")
    if BRIDGE_URL_PATH.exists():
        val = BRIDGE_URL_PATH.read_text(encoding="utf-8").strip()
        if val.startswith("https://"):
            return val.rstrip("/")
    return ""


def _load_status() -> Dict[str, Any]:
    if STATUS_PATH.exists():
        try:
            return json.loads(STATUS_PATH.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {
        "updated_at": _utc_now(),
        "autopilot_enabled": False,
        "accounts": {
            k: {
                "label": v["label"],
                "handle": v["handle"],
                "secret": v["secret"],
                "connected": False,
                "updated_at": None,
            }
            for k, v in ACCOUNTS.items()
        },
    }


def _save_status(data: Dict[str, Any]) -> Dict[str, Any]:
    data["updated_at"] = _utc_now()
    STATUS_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATUS_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(STATUS_PATH)
    return data


_git_lock = asyncio.Lock()


async def _push_status_file_to_github(commit_msg: str) -> None:
    """Commit and push ONLY state/accounts_status.json (no secrets/URLs) cleanly."""
    async with _git_lock:
        def _do_git() -> None:
            subprocess.run(
                ["git", "add", "state/accounts_status.json"],
                cwd=str(REPO_ROOT),
                capture_output=True,
                timeout=20,
            )
            diff = subprocess.run(
                ["git", "diff", "--cached", "--quiet", "--", "state/accounts_status.json"],
                cwd=str(REPO_ROOT),
                capture_output=True,
                timeout=15,
            )
            if diff.returncode == 0:
                return
            subprocess.run(
                ["git", "commit", "-m", commit_msg],
                cwd=str(REPO_ROOT),
                capture_output=True,
                timeout=20,
            )
            subprocess.run(
                ["git", "push", "origin", "HEAD:main"],
                cwd=str(REPO_ROOT),
                capture_output=True,
                timeout=30,
            )

        try:
            await asyncio.to_thread(_do_git)
        except Exception as exc:
            logger.debug("Status git push skipped: %s", exc)


async def sync_status_from_github_secrets() -> Dict[str, Any]:
    """Query `gh secret list` and `gh variable list` to keep state/accounts_status.json accurate."""
    data = _load_status()

    def _query() -> tuple[set[str], Optional[bool]]:
        present_secrets: set[str] = set()
        ap_val: Optional[bool] = None
        gh_bin = shutil.which("gh") or "/opt/antigravity/bin/gh"
        p1 = subprocess.run(
            [gh_bin, "secret", "list", "-R", REPO_SLUG, "--json", "name"],
            capture_output=True,
            text=True,
            timeout=15,
        )
        if p1.returncode == 0:
            for item in json.loads(p1.stdout or "[]"):
                if item.get("name"):
                    present_secrets.add(str(item["name"]))
        p2 = subprocess.run(
            [gh_bin, "variable", "list", "-R", REPO_SLUG, "--json", "name,value"],
            capture_output=True,
            text=True,
            timeout=15,
        )
        if p2.returncode == 0:
            for item in json.loads(p2.stdout or "[]"):
                if item.get("name") == "AUTOPILOT_ENABLED":
                    ap_val = str(item.get("value", "")).lower() == "true"
        return present_secrets, ap_val

    try:
        present, ap_val = await asyncio.to_thread(_query)
        if present:
            for k, acc in ACCOUNTS.items():
                row = data.setdefault("accounts", {}).setdefault(k, {})
                row["label"] = acc["label"]
                row["handle"] = acc["handle"]
                row["secret"] = acc["secret"]
                row["connected"] = acc["secret"] in present
        if ap_val is not None:
            data["autopilot_enabled"] = ap_val
        _save_status(data)
    except Exception as exc:
        logger.debug("GitHub secret/variable probe skipped: %s", exc)
    return data


async def _send_telegram_message(chat_id: int, text: str, reply_markup: Optional[Dict[str, Any]] = None) -> bool:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        return False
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
            r = await client.post(f"https://api.telegram.org/bot{token}/sendMessage", json=payload)
            return r.status_code == 200 and bool(r.json().get("ok"))
    except Exception as exc:
        logger.debug("Telegram send failed: %s", exc)
        return False


def _allowed_chat_id() -> int:
    raw = os.getenv("TELEGRAM_ALLOWED_CHAT_IDS", "486526460").strip()
    for part in raw.split(","):
        p = part.strip()
        if p.lstrip("-").isdigit():
            return int(p)
    return 486526460


def _telegram_keyboard(status_data: Dict[str, Any]) -> Dict[str, Any]:
    bridge_url = get_public_bridge_url()
    ap = bool(status_data.get("autopilot_enabled"))
    rows: List[List[Dict[str, Any]]] = []
    if bridge_url:
        full_bridge = f"{bridge_url}/?k={BRIDGE_KEY}"
        pages_url = (
            f"https://abdulazizaljohani.github.io/turath-swarm-os/"
            f"#bridge={urllib.parse.quote(bridge_url)}&k={BRIDGE_KEY}"
        )
        rows.append([{"text": "🔐 فتح صفحة تسجيل الدخول الموحدة (HTTPS)", "url": full_bridge}])
        rows.append([{"text": "📱 فتح لوحة المتابعة البسيطة", "url": pages_url}])
    else:
        rows.append([{"text": "📱 فتح لوحة المتابعة البسيطة", "url": "https://abdulazizaljohani.github.io/turath-swarm-os/"}])

    rows.append([{"text": "🎬 إنتاج ونشر عمل جديد الآن", "callback_data": "produce_now"}])
    rows.append(
        [
            {
                "text": f"🔄 التشغيل التلقائي المستمر: {'مفعل ✅' if ap else 'متوقف ⏸️'}",
                "callback_data": "toggle_autopilot",
            }
        ]
    )
    rows.append([{"text": "📊 تحديث حالة الحسابات الأربعة", "callback_data": "refresh_status"}])
    return {"inline_keyboard": rows}


def _telegram_status_text(status_data: Dict[str, Any]) -> str:
    accs = status_data.get("accounts") or {}
    lines = []
    for k in ("suno", "tiktok", "youtube", "instagram"):
        info = accs.get(k) or {}
        lbl = info.get("label", ACCOUNTS[k]["label"])
        hdl = info.get("handle", ACCOUNTS[k]["handle"])
        ok = bool(info.get("connected"))
        lines.append(f"• <b>{lbl}</b> (<code>{hdl}</code>): {'✅ متصل' if ok else '⏳ بانتظار الدخول'}")
    ap_txt = "مفعل كل ساعة ✅" if status_data.get("autopilot_enabled") else "متوقف حتى التشغيل ⏸️"
    bridge_url = get_public_bridge_url()
    bridge_line = f"\n\n🔗 رابط دخول الجوال المباشر:\n{bridge_url}/?k={BRIDGE_KEY}" if bridge_url else ""
    return (
        "<b>استديو عبدالعزيز الجهني — التحكم من الجوال</b>\n"
        "━━━━━━━━━━━━━━\n"
        + "\n".join(lines)
        + f"\n• التشغيل التلقائي المستمر: <b>{ap_txt}</b>"
        + bridge_line
    )


async def _trigger_github_workflow() -> tuple[bool, str]:
    def _run() -> tuple[bool, str]:
        gh_bin = shutil.which("gh") or "/opt/antigravity/bin/gh"
        proc = subprocess.run(
            [
                gh_bin,
                "workflow",
                "run",
                WORKFLOW_FILE,
                "-R",
                REPO_SLUG,
                "--ref",
                "main",
                "-f",
                "videos_per_worker=1",
                "-f",
                "dry_run=false",
            ],
            capture_output=True,
            text=True,
            timeout=25,
        )
        return proc.returncode == 0, (proc.stderr or proc.stdout or "").strip()

    return await asyncio.to_thread(_run)


async def _set_autopilot_enabled(enabled: bool) -> Dict[str, Any]:
    val_str = "true" if enabled else "false"

    def _set_var() -> None:
        gh_bin = shutil.which("gh") or "/opt/antigravity/bin/gh"
        subprocess.run(
            [gh_bin, "variable", "set", "AUTOPILOT_ENABLED", "--body", val_str, "-R", REPO_SLUG],
            capture_output=True,
            text=True,
            timeout=20,
        )

    await asyncio.to_thread(_set_var)
    data = _load_status()
    data["autopilot_enabled"] = bool(enabled)
    _save_status(data)
    asyncio.create_task(_push_status_file_to_github(f"chore(status): set autopilot_enabled={val_str}"))
    return data


class MobileBrowserSessionManager:
    """Manages a single lightweight portrait Chrome instance for interactive Android Chrome login."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._pw: Any = None
        self._context: Any = None
        self._platform: str = "suno"
        self._auto_saved_flags: Dict[str, bool] = {}
        self._last_notice: str = ""

    @property
    def current_platform(self) -> str:
        return self._platform

    def _active_page(self) -> Any:
        if not self._context:
            return None
        pages = [p for p in self._context.pages if not p.is_closed()]
        return pages[-1] if pages else None

    async def _attach_page_hooks(self, page: Any) -> None:
        try:
            await page.set_viewport_size({"width": VIEWPORT_W, "height": VIEWPORT_H})
        except Exception:
            pass
        try:
            await page.add_init_script(
                "Object.defineProperty(navigator, 'webdriver', { get: () => undefined });"
                "window.chrome = window.chrome || { runtime: {} };"
            )
        except Exception:
            pass

    async def ensure_platform(self, platform: str, reset_url: bool = False) -> Any:
        if platform not in ACCOUNTS:
            raise ValueError(f"Unknown account platform: {platform}")
        async with self._lock:
            if self._context is not None and self._platform == platform:
                page = self._active_page()
                if page is None:
                    page = await self._context.new_page()
                    await self._attach_page_hooks(page)
                    await page.goto(ACCOUNTS[platform]["url"], wait_until="domcontentloaded", timeout=45000)
                elif reset_url:
                    await page.goto(ACCOUNTS[platform]["url"], wait_until="domcontentloaded", timeout=45000)
                return page

            await self._close_context_unlocked()
            from playwright.async_api import async_playwright

            if self._pw is None:
                self._pw = await async_playwright().start()

            self._platform = platform
            self._auto_saved_flags[platform] = False
            pdir = PROFILES_DIR / platform
            pdir.mkdir(parents=True, exist_ok=True)
            chrome_path = "/usr/bin/google-chrome" if Path("/usr/bin/google-chrome").exists() else None
            launch_kw: Dict[str, Any] = {
                "user_data_dir": str(pdir),
                "headless": True,
                "viewport": {"width": VIEWPORT_W, "height": VIEWPORT_H},
                "user_agent": DESKTOP_CHROME_UA,
                "locale": "ar-SA",
                "timezone_id": "Asia/Riyadh",
                "ignore_default_args": ["--enable-automation"],
                "args": [
                    "--no-sandbox",
                    "--disable-dev-shm-usage",
                    "--disable-blink-features=AutomationControlled",
                    "--lang=ar-SA,ar,en-US",
                ],
            }
            if chrome_path:
                launch_kw["executable_path"] = chrome_path

            self._context = await self._pw.chromium.launch_persistent_context(**launch_kw)
            self._context.on("page", lambda p: asyncio.create_task(self._attach_page_hooks(p)))

            page = self._active_page() or await self._context.new_page()
            await self._attach_page_hooks(page)
            cur = ""
            try:
                cur = page.url or ""
            except Exception:
                cur = ""
            if reset_url or not cur.startswith("http"):
                try:
                    await page.goto(ACCOUNTS[platform]["url"], wait_until="domcontentloaded", timeout=45000)
                except Exception as exc:
                    logger.warning("Initial navigation warning for %s: %s", platform, exc)
            return page

    async def _close_context_unlocked(self) -> None:
        if self._context is not None:
            try:
                await self._context.close()
            except Exception:
                pass
            self._context = None

    async def shutdown(self) -> None:
        async with self._lock:
            await self._close_context_unlocked()
            if self._pw is not None:
                try:
                    await self._pw.stop()
                except Exception:
                    pass
                self._pw = None

    async def capture_frame(self) -> Optional[Dict[str, Any]]:
        async with self._lock:
            page = self._active_page()
            if page is None:
                return None
            try:
                jpg = await page.screenshot(type="jpeg", quality=62)
                return {
                    "img": base64.b64encode(jpg).decode("ascii"),
                    "url": page.url or "",
                    "platform": self._platform,
                    "notice": self._last_notice,
                }
            except Exception:
                return None

    async def perform_action(self, payload: Dict[str, Any]) -> None:
        kind = str(payload.get("type") or "")
        async with self._lock:
            page = self._active_page()
            if page is None:
                return
            try:
                if kind == "click":
                    x = max(0, min(VIEWPORT_W - 1, float(payload.get("x", 0))))
                    y = max(0, min(VIEWPORT_H - 1, float(payload.get("y", 0))))
                    await page.mouse.click(x, y)
                elif kind == "scroll":
                    dx = float(payload.get("dx", 0))
                    dy = float(payload.get("dy", 260))
                    await page.mouse.wheel(dx, dy)
                elif kind == "insert_text":
                    txt = str(payload.get("text") or "")
                    if txt:
                        await page.keyboard.insert_text(txt)
                    if payload.get("submit"):
                        await page.keyboard.press("Enter")
                elif kind == "key":
                    key = str(payload.get("key") or "")
                    if key == "CLEAR_ALL":
                        await page.keyboard.press("Control+A")
                        await page.keyboard.press("Backspace")
                    elif key in ("Tab", "Enter", "Backspace", "Escape", "ArrowDown", "ArrowUp"):
                        await page.keyboard.press(key)
                elif kind == "nav":
                    cmd = str(payload.get("cmd") or "")
                    if cmd == "back":
                        await page.go_back(wait_until="domcontentloaded", timeout=15000)
                    elif cmd == "reload":
                        await page.reload(wait_until="domcontentloaded", timeout=20000)
                    elif cmd == "goto_home":
                        await page.goto(ACCOUNTS[self._platform]["url"], wait_until="domcontentloaded", timeout=30000)
            except Exception as exc:
                logger.debug("Remote browser action %s skipped (%s)", kind, exc)

    async def check_login_detected(self) -> bool:
        async with self._lock:
            if self._context is None:
                return False
            page = self._active_page()
            cur_url = (page.url or "") if page else ""
            try:
                cookies = await self._context.cookies()
            except Exception:
                return False

            plat = self._platform
            if plat == "suno":
                has_sess = any("suno.com" in c.get("domain", "") and c.get("name") == "__session" and c.get("value") for c in cookies)
                if has_sess:
                    return True
                has_client = any("suno.com" in c.get("domain", "") and c.get("name") == "__client" and c.get("value") for c in cookies)
                if has_client and page and "suno.com" in cur_url:
                    try:
                        status_code = await page.evaluate(
                            """async () => {
                                try {
                                    const r = await fetch("https://studio-api.prod.suno.com/api/billing/info/", { credentials: "include" });
                                    return r.status;
                                } catch (_) { return 0; }
                            }"""
                        )
                        return int(status_code) == 200
                    except Exception:
                        return False
                return False

            if plat == "tiktok":
                return any(
                    "tiktok.com" in c.get("domain", "")
                    and c.get("name") in ("sessionid", "sessionid_ss", "sid_tt")
                    and bool(c.get("value"))
                    for c in cookies
                )

            if plat == "youtube":
                if "accounts.google.com" in cur_url or "youtube.com" not in cur_url:
                    return False
                names = {c.get("name"): bool(c.get("value")) for c in cookies}
                return bool(names.get("SID")) and (bool(names.get("SAPISID")) or bool(names.get("__Secure-3PAPISID")))

            if plat == "instagram":
                ig_cookies = {
                    c.get("name"): bool(c.get("value"))
                    for c in cookies
                    if "instagram.com" in c.get("domain", "")
                }
                return bool(ig_cookies.get("sessionid")) and bool(ig_cookies.get("ds_user_id"))

            return False

    async def save_current_session(self, force: bool = False) -> Dict[str, Any]:
        async with self._lock:
            if self._context is None:
                raise RuntimeError("No active browser session to save.")
            plat = self._platform
            acc = ACCOUNTS[plat]
            state = await self._context.storage_state()
            if not state.get("cookies"):
                raise RuntimeError("لم يتم العثور على كوكيز جلسة بعد — أكمل تسجيل الدخول أولاً.")

            ok = await asyncio.to_thread(sync_storage_state_to_github_secret, state, acc["secret"], REPO_SLUG)
            if not ok:
                raise RuntimeError(f"فشل رفع الجلسة المشفرة إلى GitHub Secret ({acc['secret']}).")

            self._auto_saved_flags[plat] = True
            self._last_notice = f"✅ تم حفظ وتشفير جلسة {acc['label']} ({acc['handle']}) في GitHub بنجاح!"

        st_data = _load_status()
        row = st_data.setdefault("accounts", {}).setdefault(plat, {})
        row["label"] = acc["label"]
        row["handle"] = acc["handle"]
        row["secret"] = acc["secret"]
        row["connected"] = True
        row["updated_at"] = _utc_now()
        _save_status(st_data)

        asyncio.create_task(_push_status_file_to_github(f"chore(status): mark {plat} connected"))
        asyncio.create_task(
            _send_telegram_message(
                _allowed_chat_id(),
                f"✅ <b>تم حفظ وتشفير جلسة {acc['label']} ({acc['handle']}) في GitHub Secrets!</b>\n"
                "بدون حفظ أي كلمة مرور نهائياً.",
                reply_markup=_telegram_keyboard(st_data),
            )
        )
        return {"ok": True, "platform": plat, "secret": acc["secret"], "status": st_data}


bridge_browser = MobileBrowserSessionManager()
_bg_tasks: List[asyncio.Task[Any]] = []


async def _auto_detect_login_loop() -> None:
    while True:
        await asyncio.sleep(2.5)
        try:
            plat = bridge_browser.current_platform
            if bridge_browser._auto_saved_flags.get(plat):
                continue
            if await bridge_browser.check_login_detected():
                await bridge_browser.save_current_session(force=False)
        except asyncio.CancelledError:
            break
        except Exception as exc:
            logger.debug("Auto-detect session poll note: %s", exc)


async def _telegram_bot_loop() -> None:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        logger.warning("TELEGRAM_BOT_TOKEN unset — Telegram inline controller disabled.")
        return
    offset = 0
    allowed_cid = _allowed_chat_id()
    while True:
        try:
            async with httpx.AsyncClient(timeout=40.0) as client:
                r = await client.get(
                    f"https://api.telegram.org/bot{token}/getUpdates",
                    params={"offset": offset, "timeout": 25},
                )
                if r.status_code != 200:
                    await asyncio.sleep(4.0)
                    continue
                for upd in r.json().get("result") or []:
                    offset = int(upd["update_id"]) + 1
                    cid = None
                    action = ""
                    cb_id = None
                    if "message" in upd:
                        msg = upd["message"]
                        cid = int(msg["chat"]["id"])
                        action = str(msg.get("text") or "").strip()
                    elif "callback_query" in upd:
                        cb = upd["callback_query"]
                        cid = int(cb["message"]["chat"]["id"])
                        cb_id = cb["id"]
                        action = str(cb.get("data") or "").strip()

                    if cid is None or cid != allowed_cid:
                        continue
                    if cb_id:
                        await client.post(
                            f"https://api.telegram.org/bot{token}/answerCallbackQuery",
                            json={"callback_query_id": cb_id},
                        )

                    if action in ("/start produce_now", "produce_now"):
                        ok, detail = await _trigger_github_workflow()
                        if ok:
                            await _send_telegram_message(
                                cid,
                                "🎬 <b>تم إطلاق إنتاج ونشر عمل جديد الآن على GitHub!</b>\n"
                                "سيصلك الفيديو النهائي وروابط النشر هنا ثم يُحذف نهائياً من GitHub (0 MB).",
                                reply_markup=_telegram_keyboard(_load_status()),
                            )
                        else:
                            await _send_telegram_message(cid, f"⚠️ تعذر إطلاق التشغيل الآن: {detail[:180]}")
                    elif action in ("/start toggle_autopilot", "toggle_autopilot"):
                        cur = _load_status()
                        new_state = not bool(cur.get("autopilot_enabled"))
                        updated = await _set_autopilot_enabled(new_state)
                        await _send_telegram_message(
                            cid,
                            f"🔄 تم تحديث <b>التشغيل التلقائي المستمر</b> إلى: <b>{'مفعل كل ساعة ✅' if new_state else 'متوقف ⏸️'}</b>",
                            reply_markup=_telegram_keyboard(updated),
                        )
                    elif action in ("/start", "/status", "refresh_status") or action.startswith("/start"):
                        st_data = await sync_status_from_github_secrets()
                        await _send_telegram_message(
                            cid,
                            _telegram_status_text(st_data),
                            reply_markup=_telegram_keyboard(st_data),
                        )
        except asyncio.CancelledError:
            break
        except Exception as exc:
            logger.debug("Telegram bot loop retry: %s", exc)
            await asyncio.sleep(5.0)


def _check_auth(request: Request) -> None:
    q_key = (request.query_params.get("k") or "").strip()
    c_key = (request.cookies.get(BRIDGE_COOKIE) or "").strip()
    if secrets.compare_digest(q_key, BRIDGE_KEY) or secrets.compare_digest(c_key, BRIDGE_KEY):
        return
    raise HTTPException(status_code=401, detail="Unauthorized bridge request")


app = FastAPI(title="TURATH Mobile Remote Login Bridge", version="1.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.on_event("startup")
async def _on_startup() -> None:
    await sync_status_from_github_secrets()
    _bg_tasks.append(asyncio.create_task(_auto_detect_login_loop()))
    _bg_tasks.append(asyncio.create_task(_telegram_bot_loop()))


@app.on_event("shutdown")
async def _on_shutdown() -> None:
    for t in _bg_tasks:
        t.cancel()
    await bridge_browser.shutdown()


class SwitchReq(BaseModel):
    platform: str
    reset: bool = False


class AutopilotReq(BaseModel):
    enabled: bool


BRIDGE_HTML = """<!DOCTYPE html>
<html lang="ar" dir="rtl">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no" />
  <meta name="theme-color" content="#0e1013" />
  <title>تسجيل الدخول السحابي الآمن — جوال فقط</title>
  <link rel="preconnect" href="https://fonts.googleapis.com" />
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin />
  <link href="https://fonts.googleapis.com/css2?family=Cairo:wght@600;700;800&display=swap" rel="stylesheet" />
  <style>
    :root {
      --bg: #0e1013;
      --surface: #171a20;
      --elev: #20242c;
      --line: rgba(242, 239, 233, 0.12);
      --ink: #f2efe9;
      --muted: #9e998f;
      --brass: #d4a24c;
      --green: #24a96c;
    }
    * { box-sizing: border-box; }
    html, body {
      margin: 0; padding: 0; width: 100%; overflow-x: hidden;
      background: var(--bg); color: var(--ink);
      font-family: "Cairo", "Segoe UI", sans-serif;
      font-size: 16px; line-height: 1.5;
      -webkit-tap-highlight-color: transparent;
    }
    .wrap {
      max-width: 460px; margin: 0 auto; padding: 12px 10px 44px;
      display: flex; flex-direction: column; gap: 12px;
    }
    .card {
      background: var(--surface); border: 1px solid var(--line);
      border-radius: 16px; padding: 14px;
      display: flex; flex-direction: column; gap: 10px;
    }
    h1 { margin: 0; font-size: 1.15rem; font-weight: 800; }
    .sub { margin: 0; font-size: 0.88rem; color: var(--muted); }
    .acc-list { display: flex; flex-direction: column; gap: 8px; }
    .acc-btn {
      width: 100%; min-height: 52px; padding: 10px 14px;
      border-radius: 12px; border: 1px solid var(--line);
      background: var(--elev); color: var(--ink); font-family: inherit;
      display: flex; align-items: center; justify-content: space-between; gap: 10px;
      cursor: pointer; text-align: right;
    }
    .acc-btn.active { border-color: var(--brass); background: #262219; }
    .acc-meta strong { display: block; font-size: 1rem; font-weight: 800; }
    .acc-meta span { font-size: 0.82rem; color: var(--muted); direction: ltr; display: inline-block; }
    .badge {
      padding: 4px 10px; border-radius: 999px; font-size: 0.8rem; font-weight: 700;
      background: rgba(212, 162, 76, 0.16); color: var(--brass); white-space: nowrap;
    }
    .badge.ok { background: rgba(36, 169, 108, 0.18); color: var(--green); }
    .url-bar {
      padding: 8px 12px; border-radius: 10px; background: var(--bg);
      border: 1px solid var(--line); font-size: 0.78rem; color: var(--muted);
      direction: ltr; white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
    }
    .screen-wrap {
      position: relative; width: 100%; border-radius: 14px; overflow: hidden;
      border: 1px solid var(--line); background: #000;
      aspect-ratio: 430 / 760;
    }
    #remote-screen {
      width: 100%; height: 100%; display: block; object-fit: contain;
      touch-action: manipulation; user-select: none;
    }
    .ripple {
      position: absolute; width: 28px; height: 28px; margin: -14px 0 0 -14px;
      border-radius: 50%; border: 2px solid var(--brass);
      background: rgba(212, 162, 76, 0.25); pointer-events: none;
      animation: pop 0.45s ease-out forwards;
    }
    @keyframes pop {
      from { transform: scale(0.5); opacity: 1; }
      to { transform: scale(1.7); opacity: 0; }
    }
    .input-row { display: flex; gap: 8px; align-items: center; }
    .txt-in {
      flex: 1; min-height: 48px; padding: 10px 12px; border-radius: 10px;
      border: 1px solid var(--line); background: var(--bg); color: var(--ink);
      font-family: inherit; font-size: 1rem;
    }
    .icon-btn {
      min-width: 48px; min-height: 48px; border-radius: 10px;
      border: 1px solid var(--line); background: var(--elev); color: var(--ink);
      font-size: 1rem; cursor: pointer; font-family: inherit; font-weight: 700;
    }
    .btn-row { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }
    .mini-grid { display: grid; grid-template-columns: repeat(4, 1fr); gap: 6px; }
    .btn {
      min-height: 48px; padding: 10px 12px; border-radius: 11px;
      border: 1px solid var(--line); background: var(--elev); color: var(--ink);
      font-family: inherit; font-size: 0.94rem; font-weight: 700; cursor: pointer;
    }
    .btn-brass { background: var(--brass); color: #14110b; border-color: transparent; font-weight: 800; }
    .btn-green { background: var(--green); color: #09130d; border-color: transparent; font-weight: 800; min-height: 54px; font-size: 1rem; }
    .btn-mini { min-height: 42px; font-size: 0.84rem; padding: 6px 4px; }
    .toggle-row {
      display: flex; align-items: center; justify-content: space-between; gap: 10px;
      min-height: 54px; padding: 10px 14px; border-radius: 12px;
      background: var(--elev); border: 1px solid var(--line); cursor: pointer;
    }
    .switch {
      position: relative; width: 54px; height: 30px; border-radius: 999px;
      background: #2f3540; flex-shrink: 0;
    }
    .switch::after {
      content: ""; position: absolute; top: 3px; left: 3px; width: 24px; height: 24px;
      border-radius: 50%; background: var(--ink); transition: transform 0.2s ease;
    }
    .switch.on { background: var(--green); }
    .switch.on::after { transform: translateX(24px); }
    .toast {
      position: fixed; left: 12px; right: 12px; bottom: 16px; max-width: 436px; margin: 0 auto;
      padding: 12px 14px; border-radius: 12px; background: #1e232c;
      border: 1px solid var(--brass); text-align: center; font-size: 0.92rem;
      font-weight: 700; display: none; z-index: 99;
    }
    a.btn-link {
      text-decoration: none; display: flex; align-items: center; justify-content: center;
    }
  </style>
</head>
<body>
  <main class="wrap">
    <section class="card">
      <h1>تسجيل الدخول السحابي الموحد — الجوال</h1>
      <p class="sub">اختر الحساب بالأسفل ثم سجل دخولك مباشرة داخل الشاشة، وتُشفّر الجلسة وتُرفع لـ GitHub Secrets تلقائياً دون حفظ كلمة المرور.</p>
      <div id="acc-list" class="acc-list"></div>
    </section>

    <section class="card">
      <div id="url-bar" class="url-bar">جاري تشغيل المتصفح التفاعلي...</div>
      <div id="screen-wrap" class="screen-wrap">
        <img id="remote-screen" alt="شاشة تسجيل الدخول المباشرة" />
      </div>

      <p class="sub" style="margin-top:2px;">اضغط على خانة الكتابة في الشاشة بالأعلى، ثم اكتب هنا البريد أو كلمة المرور أو رمز التحقق:</p>
      <div class="input-row">
        <input id="type-box" class="txt-in" dir="auto" autocomplete="off" placeholder="اكتب النص أو رمز التحقق OTP هنا..." />
        <button id="btn-eye" class="icon-btn" type="button" title="إخفاء أو إظهار النص">👁️</button>
      </div>
      <div class="btn-row">
        <button id="btn-send-text" class="btn btn-brass" type="button">إرسال للخانة</button>
        <button id="btn-send-enter" class="btn btn-brass" type="button">إرسال ومتابعة ↵</button>
      </div>

      <div class="mini-grid">
        <button class="btn btn-mini" data-key="Tab" type="button">التالي Tab</button>
        <button class="btn btn-mini" data-key="Backspace" type="button">مسح ⌫</button>
        <button class="btn btn-mini" data-key="CLEAR_ALL" type="button">مسح الكل</button>
        <button class="btn btn-mini" data-key="Enter" type="button">موافق ↵</button>
        <button class="btn btn-mini" data-scroll="-260" type="button">⬆ للأعلى</button>
        <button class="btn btn-mini" data-scroll="260" type="button">⬇ للأسفل</button>
        <button class="btn btn-mini" data-nav="back" type="button">↩ رجوع</button>
        <button class="btn btn-mini" data-nav="reload" type="button">↺ تحديث</button>
      </div>

      <button id="btn-save-session" class="btn btn-green" type="button">✅ أتممت الدخول — احفظ الجلسة في GitHub الآن</button>
    </section>

    <section class="card">
      <button id="btn-produce-now" class="btn btn-brass" type="button" style="min-height:54px;font-size:1.02rem;">🎬 إنتاج ونشر أول عمل حقيقي الآن</button>
      <div id="toggle-autopilot" class="toggle-row" role="switch" aria-checked="false" tabindex="0">
        <div>
          <strong style="display:block;">🔄 التشغيل التلقائي المستمر</strong>
          <span id="autopilot-lbl" class="sub">الحالة: متوقف</span>
        </div>
        <div id="autopilot-sw" class="switch"></div>
      </div>
      <a id="pages-link" class="btn btn-link" href="https://abdulazizaljohani.github.io/turath-swarm-os/" target="_blank" rel="noopener">📱 فتح لوحة المتابعة والمنشورات</a>
    </section>
  </main>

  <div id="toast" class="toast"></div>

  <script>
    const $ = (id) => document.getElementById(id);
    const params = new URLSearchParams(location.search);
    const KEY = params.get("k") || "__BRIDGE_KEY__";
    let currentPlatform = "suno";
    let switchingLock = false;
    let autopilotEnabled = false;
    let statusAccounts = {};
    let ws = null;
    let lastWsFrameAt = 0;
    let isMasked = false;
    let lastNotice = "";

    const PAGES_BASE = "https://abdulazizaljohani.github.io/turath-swarm-os/";
    $("pages-link").href = `${PAGES_BASE}#bridge=${encodeURIComponent(location.origin)}&k=${encodeURIComponent(KEY)}`;

    function showToast(msg) {
      const t = $("toast");
      t.textContent = msg;
      t.style.display = "block";
      clearTimeout(t._tm);
      t._tm = setTimeout(() => { t.style.display = "none"; }, 4200);
    }

    function applyFrameData(msg) {
      if (!msg || !msg.img) return;
      if (switchingLock) {
        if (msg.platform === currentPlatform) {
          switchingLock = false;
        } else {
          return;
        }
      }
      $("remote-screen").src = "data:image/jpeg;base64," + msg.img;
      $("url-bar").textContent = msg.url || currentPlatform;
      if (msg.platform && msg.platform !== currentPlatform) {
        currentPlatform = msg.platform;
      }
      if (msg.status) renderAccounts(msg.status);
      if (msg.notice && msg.notice !== lastNotice) {
        lastNotice = msg.notice;
        showToast(msg.notice);
      }
    }

    function renderAccounts(data) {
      if (!data) return;
      statusAccounts = data.accounts || {};
      autopilotEnabled = Boolean(data.autopilot_enabled);
      $("toggle-autopilot").setAttribute("aria-checked", String(autopilotEnabled));
      $("autopilot-sw").className = autopilotEnabled ? "switch on" : "switch";
      $("autopilot-lbl").textContent = autopilotEnabled ? "الحالة: مفعل كل ساعة" : "الحالة: متوقف";

      const order = ["suno", "tiktok", "youtube", "instagram"];
      $("acc-list").innerHTML = order.map((id) => {
        const a = statusAccounts[id] || {};
        const ok = Boolean(a.connected);
        const cls = id === currentPlatform ? "acc-btn active" : "acc-btn";
        return `<button class="${cls}" data-plat="${id}" type="button">
          <div class="acc-meta">
            <strong>${a.label || id}</strong>
            <span>${a.handle || ""}</span>
          </div>
          <span class="${ok ? "badge ok" : "badge"}">${ok ? "✅ متصل" : "⏳ سجل الدخول"}</span>
        </button>`;
      }).join("");

      $("acc-list").querySelectorAll(".acc-btn").forEach((btn) => {
        btn.addEventListener("click", () => switchAccount(btn.dataset.plat));
      });
    }

    async function refreshStatus() {
      try {
        const r = await fetch(`/api/status?k=${encodeURIComponent(KEY)}`);
        if (r.ok) renderAccounts(await r.json());
      } catch (_) {}
    }

    async function switchAccount(plat) {
      switchingLock = true;
      currentPlatform = plat;
      renderAccounts({ accounts: statusAccounts, autopilot_enabled: autopilotEnabled });
      showToast(`جاري فتح ${plat}...`);
      try {
        await fetch(`/api/switch?k=${encodeURIComponent(KEY)}`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ platform: plat, reset: false }),
        });
      } catch (_) {}
      setTimeout(() => { switchingLock = false; }, 2500);
    }

    async function sendAction(payload) {
      if (ws && ws.readyState === WebSocket.OPEN) {
        ws.send(JSON.stringify(payload));
        return;
      }
      try {
        await fetch(`/api/action?k=${encodeURIComponent(KEY)}`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
      } catch (_) {}
    }

    function connectWebSocket() {
      const proto = location.protocol === "https:" ? "wss:" : "ws:";
      ws = new WebSocket(`${proto}//${location.host}/ws/screen?k=${encodeURIComponent(KEY)}`);
      ws.onmessage = (ev) => {
        try {
          const msg = JSON.parse(ev.data);
          if (msg.type === "frame") {
            lastWsFrameAt = Date.now();
            applyFrameData(msg);
          }
        } catch (_) {}
      };
      ws.onclose = () => {
        setTimeout(connectWebSocket, 1800);
      };
    }

    setInterval(async () => {
      if (Date.now() - lastWsFrameAt < 2200) return;
      try {
        const r = await fetch(`/api/frame?k=${encodeURIComponent(KEY)}`);
        if (r.ok) applyFrameData(await r.json());
      } catch (_) {}
    }, 900);

    $("remote-screen").addEventListener("click", (ev) => {
      const rect = ev.target.getBoundingClientRect();
      const rx = ((ev.clientX - rect.left) / rect.width) * 430;
      const ry = ((ev.clientY - rect.top) / rect.height) * 760;
      const dot = document.createElement("div");
      dot.className = "ripple";
      dot.style.left = `${ev.clientX - rect.left}px`;
      dot.style.top = `${ev.clientY - rect.top}px`;
      $("screen-wrap").appendChild(dot);
      setTimeout(() => dot.remove(), 480);
      sendAction({ type: "click", x: Math.round(rx), y: Math.round(ry) });
    });

    $("btn-eye").addEventListener("click", () => {
      isMasked = !isMasked;
      $("type-box").type = isMasked ? "password" : "text";
      $("btn-eye").textContent = isMasked ? "🙈" : "👁️";
    });

    function flushInput(submit) {
      const box = $("type-box");
      const val = box.value;
      if (!val) {
        if (submit) sendAction({ type: "key", key: "Enter" });
        return;
      }
      sendAction({ type: "insert_text", text: val, submit });
      box.value = "";
    }

    $("btn-send-text").addEventListener("click", () => flushInput(false));
    $("btn-send-enter").addEventListener("click", () => flushInput(true));
    $("type-box").addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        flushInput(true);
      }
    });

    document.querySelectorAll("[data-key]").forEach((btn) => {
      btn.addEventListener("click", () => sendAction({ type: "key", key: btn.dataset.key }));
    });
    document.querySelectorAll("[data-scroll]").forEach((btn) => {
      btn.addEventListener("click", () => sendAction({ type: "scroll", dx: 0, dy: Number(btn.dataset.scroll) }));
    });
    document.querySelectorAll("[data-nav]").forEach((btn) => {
      btn.addEventListener("click", () => sendAction({ type: "nav", cmd: btn.dataset.nav }));
    });

    $("btn-save-session").addEventListener("click", async () => {
      const btn = $("btn-save-session");
      btn.disabled = true;
      btn.textContent = "جاري تشفير الجلسة وحفظها في GitHub...";
      try {
        const r = await fetch(`/api/save-session?k=${encodeURIComponent(KEY)}`, { method: "POST" });
        const d = await r.json();
        if (!r.ok) {
          showToast(d.detail || "تعذر حفظ الجلسة");
        } else {
          if (d.status) renderAccounts(d.status);
          showToast(`✅ تم حفظ وتشفير ${d.secret} في GitHub! انتقل للحساب التالي.`);
        }
      } catch (e) {
        showToast("خطأ في الاتصال بالخادم");
      } finally {
        btn.disabled = false;
        btn.textContent = "✅ أتممت الدخول — احفظ الجلسة في GitHub الآن";
      }
    });

    $("btn-produce-now").addEventListener("click", async () => {
      const btn = $("btn-produce-now");
      btn.disabled = true;
      btn.textContent = "جاري إطلاق الإنتاج الآن...";
      try {
        const r = await fetch(`/api/trigger-now?k=${encodeURIComponent(KEY)}`, { method: "POST" });
        const d = await r.json();
        showToast(r.ok ? "🎬 تم إطلاق الإنتاج! سيصلك الفيديو على تليجرام عند الاكتمال." : (d.detail || "تعذر الإطلاق"));
      } catch (_) {
        showToast("خطأ في الاتصال");
      } finally {
        btn.disabled = false;
        btn.textContent = "🎬 إنتاج ونشر أول عمل حقيقي الآن";
      }
    });

    $("toggle-autopilot").addEventListener("click", async () => {
      try {
        const r = await fetch(`/api/autopilot?k=${encodeURIComponent(KEY)}`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ enabled: !autopilotEnabled }),
        });
        if (r.ok) {
          const d = await r.json();
          renderAccounts(d);
          showToast(d.autopilot_enabled ? "تم تفعيل التشغيل التلقائي المستمر ✅" : "تم إيقاف التشغيل التلقائي المستمر ⏸️");
        }
      } catch (_) {}
    });

    refreshStatus();
    switchAccount("suno");
    connectWebSocket();
  </script>
</body>
</html>
"""


@app.get("/", response_class=HTMLResponse)
async def bridge_index(request: Request, response: Response) -> HTMLResponse:
    _check_auth(request)
    is_https = request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"
    response.set_cookie(
        key=BRIDGE_COOKIE,
        value=BRIDGE_KEY,
        httponly=True,
        samesite="none" if is_https else "lax",
        secure=is_https,
        max_age=60 * 60 * 24 * 7,
    )
    html = BRIDGE_HTML.replace("__BRIDGE_KEY__", BRIDGE_KEY)
    return HTMLResponse(content=html)


@app.get("/api/health")
async def bridge_health() -> Dict[str, Any]:
    return {"ok": True, "service": "turath-login-bridge"}


@app.get("/api/status")
async def api_status(request: Request) -> Dict[str, Any]:
    _check_auth(request)
    return await sync_status_from_github_secrets()


@app.post("/api/switch")
async def api_switch(req: SwitchReq, request: Request) -> Dict[str, Any]:
    _check_auth(request)
    if req.platform not in ACCOUNTS:
        raise HTTPException(status_code=400, detail="Unsupported account")
    await bridge_browser.ensure_platform(req.platform, reset_url=req.reset)
    return {"ok": True, "platform": req.platform}


@app.get("/api/frame")
async def api_frame(request: Request) -> Dict[str, Any]:
    _check_auth(request)
    await bridge_browser.ensure_platform(bridge_browser.current_platform)
    frame = await bridge_browser.capture_frame()
    if not frame:
        raise HTTPException(status_code=503, detail="Browser frame unavailable")
    frame["status"] = _load_status()
    return frame


@app.post("/api/action")
async def api_action(request: Request) -> Dict[str, Any]:
    _check_auth(request)
    payload = await request.json()
    await bridge_browser.perform_action(payload)
    return {"ok": True}


@app.post("/api/save-session")
async def api_save_session(request: Request) -> Dict[str, Any]:
    _check_auth(request)
    try:
        return await bridge_browser.save_current_session(force=True)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/trigger-now")
async def api_trigger_now(request: Request) -> Dict[str, Any]:
    _check_auth(request)
    ok, detail = await _trigger_github_workflow()
    if not ok:
        raise HTTPException(status_code=500, detail=detail or "Failed to dispatch workflow")
    return {"ok": True}


@app.post("/api/autopilot")
async def api_autopilot(req: AutopilotReq, request: Request) -> Dict[str, Any]:
    _check_auth(request)
    return await _set_autopilot_enabled(req.enabled)


@app.websocket("/ws/screen")
async def ws_screen(ws: WebSocket) -> None:
    q_key = (ws.query_params.get("k") or "").strip()
    c_key = (ws.cookies.get(BRIDGE_COOKIE) or "").strip()
    if not (secrets.compare_digest(q_key, BRIDGE_KEY) or secrets.compare_digest(c_key, BRIDGE_KEY)):
        await ws.close(code=1008)
        return

    await ws.accept()
    await bridge_browser.ensure_platform(bridge_browser.current_platform)

    async def _receiver() -> None:
        while True:
            raw = await ws.receive_text()
            payload = json.loads(raw)
            await bridge_browser.perform_action(payload)

    recv_task = asyncio.create_task(_receiver())
    try:
        while True:
            frame = await bridge_browser.capture_frame()
            if frame:
                frame["type"] = "frame"
                frame["status"] = _load_status()
                await ws.send_json(frame)
            await asyncio.sleep(0.32)
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        logger.debug("WebSocket session ended: %s", exc)
    finally:
        recv_task.cancel()
