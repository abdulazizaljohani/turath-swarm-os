"""
Mobile-Only Zero-Lag HTTPS Native Auto-Login Bridge & Telegram Controller (mobile/login_bridge.py)
Designed 100% for Android Chrome portrait screen:
  - Native HTML <form> with Chrome Password Manager Autofill (autocomplete="username", "current-password", "one-time-code")
  - Automated Playwright Chrome login engine driving YouTube/Google, Suno, TikTok, Instagram in 0ms server-side
  - Native 2FA handling (SMS/Email OTP, Google 2-digit phone tap approval, 1-tap Google SSO reuse)
  - On-demand emergency screenshot drawer ONLY if human verification is requested (no WebSocket lag)
  - Encrypts captured Playwright storage_state directly into GitHub Secrets (zero plaintext passwords saved)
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
import re
import secrets
import shutil
import subprocess
import urllib.parse
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
import httpx
from pydantic import BaseModel

from core.session_manager import (
    DESKTOP_CHROME_UA,
    hydrate_env_from_vault,
    push_state_files_to_git,
    sync_storage_state_to_github_secret,
    vault_connected_secrets,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
logging.getLogger("uvicorn.access").setLevel(logging.WARNING)

logger = logging.getLogger("turath.login_bridge")

REPO_ROOT = Path(__file__).resolve().parent.parent
STATUS_PATH = REPO_ROOT / "state" / "accounts_status.json"
REPO_SLUG = "abdulazizaljohani/turath-swarm-os"
WORKFLOW_FILE = "turath_swarm_autopilot.yml"

BRIDGE_KEY_PATH = Path("/tmp/turath_bridge_secret.txt")
BRIDGE_URL_PATH = Path("/tmp/turath_bridge_url.txt")
PROFILES_DIR = Path("/tmp/turath_bridge_profiles")
PROFILES_DIR.mkdir(parents=True, exist_ok=True)
GOOGLE_SSO_PATH = PROFILES_DIR / "_google_sso.json"

BRIDGE_COOKIE = "turath_bridge_auth"
VIEWPORT_W = 1280
VIEWPORT_H = 860

ACCOUNTS: Dict[str, Dict[str, str]] = {
    "youtube": {
        "id": "youtube",
        "label": "YouTube",
        "handle": "@aljohani_studio",
        "secret": "YOUTUBE_COOKIES_JSON",
        "url": "https://accounts.google.com/ServiceLogin?service=youtube&hl=ar&continue=https%3A%2F%2Fstudio.youtube.com",
    },
    "suno": {
        "id": "suno",
        "label": "Suno",
        "handle": "@commandingtechnology791",
        "secret": "SUNO_COOKIES_JSON",
        "url": "https://suno.com/sign-in",
    },
    "tiktok": {
        "id": "tiktok",
        "label": "TikTok",
        "handle": "@azizalsaleem",
        "secret": "TIKTOK_COOKIES_JSON",
        "url": "https://www.tiktok.com/login/phone-or-email/email",
    },
    "instagram": {
        "id": "instagram",
        "label": "Instagram",
        "handle": "@abdulaziz_aljohani1",
        "secret": "INSTAGRAM_COOKIES_JSON",
        "url": "https://www.instagram.com/",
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
            d = json.loads(STATUS_PATH.read_text(encoding="utf-8"))
            d["has_google_sso"] = GOOGLE_SSO_PATH.exists()
            return d
        except Exception:
            pass
    return {
        "updated_at": _utc_now(),
        "autopilot_enabled": False,
        "has_google_sso": GOOGLE_SSO_PATH.exists(),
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
    clean = dict(data)
    clean.pop("has_google_sso", None)
    clean["updated_at"] = _utc_now()
    STATUS_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATUS_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(clean, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(STATUS_PATH)
    out = dict(clean)
    out["has_google_sso"] = GOOGLE_SSO_PATH.exists()
    return out


_git_lock = asyncio.Lock()


async def _push_status_file_to_github(commit_msg: str) -> None:
    """Commit and push state/.vault.enc & state/accounts_status.json cleanly."""
    async with _git_lock:
        try:
            await asyncio.to_thread(push_state_files_to_git, commit_msg)
        except Exception as exc:
            logger.debug("Status git push skipped: %s", exc)


async def sync_status_from_github_secrets() -> Dict[str, Any]:
    """Combine 256-bit encrypted session vault state + GitHub Secrets/Variables to keep status accurate."""
    data = _load_status()
    vault_present = vault_connected_secrets()

    def _query() -> tuple[set[str], Optional[bool]]:
        present_secrets: set[str] = set()
        ap_val: Optional[bool] = None
        if os.getenv("GITHUB_ACTIONS", "").lower() == "true" and not os.getenv("GH_SECRETS_TOKEN", "").strip():
            return present_secrets, None
        gh_bin = shutil.which("gh") or "/opt/antigravity/bin/gh"
        if not Path(gh_bin).exists() and not shutil.which("gh"):
            return present_secrets, None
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
        combined = vault_present | present
        for k, acc in ACCOUNTS.items():
            row = data.setdefault("accounts", {}).setdefault(k, {})
            row["label"] = acc["label"]
            row["handle"] = acc["handle"]
            row["secret"] = acc["secret"]
            if acc["secret"] in combined:
                row["connected"] = True
            elif present or os.getenv("SESSION_VAULT_KEY") or Path("/tmp/turath_vault_key.txt").exists():
                row["connected"] = False
        if ap_val is not None and not os.getenv("GITHUB_ACTIONS"):
            # Preserve explicit status file toggle if already saved
            data["autopilot_enabled"] = bool(data.get("autopilot_enabled")) or ap_val
        data = _save_status(data)
    except Exception as exc:
        logger.debug("GitHub secret/variable probe skipped: %s", exc)
    data["has_google_sso"] = GOOGLE_SSO_PATH.exists()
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
    for k in ("youtube", "suno", "tiktok", "instagram"):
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
    api_token = (
        os.getenv("GH_SECRETS_TOKEN", "").strip()
        or os.getenv("GITHUB_TOKEN", "").strip()
        or os.getenv("GH_TOKEN", "").strip()
    )
    if api_token:
        try:
            async with httpx.AsyncClient(timeout=20.0) as client:
                r = await client.post(
                    f"https://api.github.com/repos/{REPO_SLUG}/actions/workflows/{WORKFLOW_FILE}/dispatches",
                    headers={
                        "Accept": "application/vnd.github+json",
                        "Authorization": f"Bearer {api_token}",
                        "X-GitHub-Api-Version": "2022-11-28",
                    },
                    json={
                        "ref": "main",
                        "inputs": {
                            "videos_per_worker": "1",
                            "dry_run": "false",
                        },
                    },
                )
                if r.status_code in (200, 201, 204):
                    return True, ""
                logger.warning("REST workflow dispatch returned HTTP %d: %s", r.status_code, r.text[:160])
        except Exception as exc:
            logger.debug("REST workflow dispatch fallback to gh CLI: %s", exc)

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
        if os.getenv("GITHUB_ACTIONS", "").lower() == "true" and not os.getenv("GH_SECRETS_TOKEN", "").strip():
            return
        gh_bin = shutil.which("gh") or "/opt/antigravity/bin/gh"
        if Path(gh_bin).exists() or shutil.which("gh"):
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
    await _push_status_file_to_github(f"chore(status): set autopilot_enabled={val_str}")
    return data


class AutoLoginEngine:
    """Native instant server-side Chrome login engine driving 1-click & form sign-ins."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._pw: Any = None
        self._context: Any = None
        self._platform: str = "youtube"
        self._poll_task: Optional[asyncio.Task[Any]] = None
        self._first_production_dispatched: bool = False

    @property
    def current_platform(self) -> str:
        return self._platform

    def _active_page(self) -> Any:
        if not self._context:
            return None
        pages = [p for p in self._context.pages if not p.is_closed()]
        return pages[-1] if pages else None

    async def _attach_hooks(self, page: Any) -> None:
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

    async def _close_context_unlocked(self) -> None:
        if self._context is not None:
            try:
                await self._context.close()
            except Exception:
                pass
            self._context = None

    async def shutdown(self) -> None:
        if self._poll_task:
            self._poll_task.cancel()
        async with self._lock:
            await self._close_context_unlocked()
            if self._pw is not None:
                try:
                    await self._pw.stop()
                except Exception:
                    pass
                self._pw = None

    async def _open_fresh_context_unlocked(self, platform: str) -> Any:
        if self._poll_task:
            self._poll_task.cancel()
            self._poll_task = None
        await self._close_context_unlocked()

        from playwright.async_api import async_playwright

        if self._pw is None:
            self._pw = await async_playwright().start()

        self._platform = platform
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
        self._context.on("page", lambda p: asyncio.create_task(self._attach_hooks(p)))
        page = self._active_page() or await self._context.new_page()
        await self._attach_hooks(page)
        return page

    async def _save_google_sso_cookies_unlocked(self) -> None:
        if not self._context:
            return
        try:
            cookies = await self._context.cookies()
            google_cookies = [
                c for c in cookies if "google." in str(c.get("domain", ""))
            ]
            if any(c.get("name") == "SID" and c.get("value") for c in google_cookies):
                tmp = GOOGLE_SSO_PATH.with_suffix(".tmp")
                tmp.write_text(json.dumps(google_cookies), encoding="utf-8")
                os.chmod(tmp, 0o600)
                tmp.replace(GOOGLE_SSO_PATH)
                os.chmod(GOOGLE_SSO_PATH, 0o600)
        except Exception as exc:
            logger.debug("Google SSO cache save skipped: %s", exc)

    async def _preload_google_sso_unlocked(self) -> bool:
        if not self._context or not GOOGLE_SSO_PATH.exists():
            return False
        try:
            cookies = json.loads(GOOGLE_SSO_PATH.read_text(encoding="utf-8"))
            if isinstance(cookies, list) and cookies:
                await self._context.add_cookies(cookies)
                return True
        except Exception as exc:
            logger.debug("Google SSO preload skipped: %s", exc)
        return False

    async def _is_platform_authenticated_unlocked(self, plat: str) -> bool:
        if not self._context:
            return False
        page = self._active_page()
        cur_url = (page.url or "") if page else ""
        try:
            cookies = await self._context.cookies()
        except Exception:
            return False

        if plat == "youtube":
            if "accounts.google.com" in cur_url or "youtube.com" not in cur_url:
                return False
            names = {c.get("name"): bool(c.get("value")) for c in cookies}
            return bool(names.get("SID")) and (bool(names.get("SAPISID")) or bool(names.get("__Secure-3PAPISID")))

        if plat == "suno":
            has_sess = any("suno.com" in c.get("domain", "") and c.get("name") == "__session" and c.get("value") for c in cookies)
            if has_sess:
                return True
            has_client = any("suno.com" in c.get("domain", "") and c.get("name") == "__client" and c.get("value") for c in cookies)
            if has_client and page and "suno.com" in cur_url and "/sign-in" not in cur_url:
                try:
                    code = await page.evaluate(
                        """async () => {
                            try {
                                const r = await fetch("https://studio-api.prod.suno.com/api/billing/info/", { credentials: "include" });
                                return r.status;
                            } catch (_) { return 0; }
                        }"""
                    )
                    return int(code) == 200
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

        if plat == "instagram":
            ig = {
                c.get("name"): bool(c.get("value"))
                for c in cookies
                if "instagram.com" in c.get("domain", "")
            }
            return bool(ig.get("sessionid")) and bool(ig.get("ds_user_id"))

        return False

    async def _finalize_connected_unlocked(self, plat: str) -> Dict[str, Any]:
        acc = ACCOUNTS[plat]
        if plat == "youtube" or any(
            "google." in c.get("domain", "") and c.get("name") == "SID"
            for c in (await self._context.cookies())
        ):
            await self._save_google_sso_cookies_unlocked()

        state = await self._context.storage_state()
        if not state.get("cookies"):
            raise RuntimeError("لم يتم العثور على ملفات الجلسة بعد — أكمل تسجيل الدخول أولاً.")

        st_data = _load_status()
        row = st_data.setdefault("accounts", {}).setdefault(plat, {})
        row["label"] = acc["label"]
        row["handle"] = acc["handle"]
        row["secret"] = acc["secret"]
        row["connected"] = True
        row["updated_at"] = _utc_now()

        all_four_connected = all(
            bool((st_data.get("accounts") or {}).get(k, {}).get("connected"))
            for k in ACCOUNTS
        )
        if all_four_connected:
            st_data["autopilot_enabled"] = True

        st_data = _save_status(st_data)

        async with _git_lock:
            ok = await asyncio.to_thread(sync_storage_state_to_github_secret, state, acc["secret"], REPO_SLUG, True)
        if not ok:
            raise RuntimeError(f"تعذر رفع الجلسة المشفرة إلى GitHub ({acc['secret']}).")

        if all_four_connected and not self._first_production_dispatched:
            self._first_production_dispatched = True
            asyncio.create_task(self._auto_launch_first_video(st_data))
        else:
            asyncio.create_task(
                _send_telegram_message(
                    _allowed_chat_id(),
                    f"✅ <b>تم حفظ وتشفير جلسة {acc['label']} ({acc['handle']}) بنجاح!</b>",
                    reply_markup=_telegram_keyboard(st_data),
                )
            )
        return {
            "state": "connected",
            "platform": plat,
            "secret": acc["secret"],
            "message": (
                f"✅ تم تسجيل دخول {acc['label']} وتشفير الجلسة! 🎉 اكتملت الحسابات الأربعة وتم إطلاق أول فيديو حقيقي تلقائياً الآن!"
                if all_four_connected
                else f"✅ تم تسجيل دخول {acc['label']} وتشفير الجلسة في GitHub بنجاح!"
            ),
            "status": st_data,
        }

    async def _auto_launch_first_video(self, st_data: Dict[str, Any]) -> None:
        try:
            await _set_autopilot_enabled(True)
            ok, detail = await _trigger_github_workflow()
            if ok:
                await _send_telegram_message(
                    _allowed_chat_id(),
                    "🎉 <b>اكتمل ربط حساباتك الأربعة بنجاح!</b>\n"
                    "━━━━━━━━━━━━━━\n"
                    "🎬 تم إطلاق <b>أول إنتاج حقيقي (عمل واحد كامل)</b> الآن تلقائياً على GitHub Actions وتفعيل التكرار التلقائي المستمر!\n"
                    "سيصلك الفيديو النهائي وروابط النشر الثلاثة هنا فور انتهاء التصيير والنشر ثم يُحذف كل شيء (0 MB).",
                    reply_markup=_telegram_keyboard(st_data),
                )
            else:
                await _send_telegram_message(
                    _allowed_chat_id(),
                    f"✅ اكتمل ربط الحسابات الأربعة! اضغط زر (إنتاج ونشر عمل جديد الآن) لإطلاق الفيديو الأول. ({detail[:100]})",
                    reply_markup=_telegram_keyboard(st_data),
                )
        except Exception as exc:
            logger.debug("Auto-launch first video warning: %s", exc)

    async def _click_first(self, page: Any, selectors: List[str], timeout_ms: int = 2500) -> bool:
        for sel in selectors:
            try:
                loc = page.locator(sel).first
                if await loc.count() and await loc.is_visible():
                    await loc.click(timeout=timeout_ms)
                    return True
            except Exception:
                continue
        return False

    async def _wait_visible(self, page: Any, selectors: List[str], timeout_sec: float = 8.0) -> Any:
        deadline = asyncio.get_event_loop().time() + timeout_sec
        while asyncio.get_event_loop().time() < deadline:
            p = self._active_page() or page
            for sel in selectors:
                try:
                    loc = p.locator(sel).first
                    if await loc.count() and await loc.is_visible():
                        return loc
                except Exception:
                    continue
            await asyncio.sleep(0.25)
        return None

    GOOGLE_CHALLENGE_LIST_JS = """() => {
        const nodes = [...document.querySelectorAll('[data-challengetype], ul li [role="link"], form [role="link"]')];
        const out = [];
        const seen = new Set();
        const skipRe = /مفتاح المرور|مفتاح أمان|passkey|security key/i;
        for (let i = 0; i < nodes.length; i++) {
            const el = nodes[i];
            if (!el || el.offsetParent === null) continue;
            const txt = (el.innerText || "").replace(/\\s+/g, " ").trim();
            if (!txt || txt.length < 3 || skipRe.test(txt) || seen.has(txt)) continue;
            seen.add(txt);
            el.setAttribute("data-turath-choice", String(out.length));
            out.push({index: out.length, label: txt.slice(0, 140)});
        }
        return out;
    }"""

    UNIVERSAL_CHALLENGE_INPUT_JS = """() => {
        const inputs = [...document.querySelectorAll('input')];
        for (const el of inputs) {
            if (!el || el.offsetParent === null) continue;
            const tp = (el.type || "text").toLowerCase();
            if (!["text", "tel", "email", "number", "password"].includes(tp)) continue;
            if (el.id === "identifierId" || el.name === "identifier" || el.name === "Passwd") continue;
            const h1 = document.querySelector("h1, [role='heading']");
            const desc = document.querySelector("h1 ~ div, [data-sub-title], form p");
            const h1t = h1 ? (h1.innerText || "").replace(/\\s+/g, " ").trim() : "";
            const dt = desc ? (desc.innerText || "").replace(/\\s+/g, " ").trim() : "";
            const lbl = (el.getAttribute("aria-label") || el.placeholder || "").trim();
            const hint = ((el.id || "") + " " + (el.name || "") + " " + (el.autocomplete || "")).toLowerCase();
            let kind = "text";
            if (tp === "password") kind = "password";
            else if (tp === "tel" || hint.includes("phone") || hint.includes("mobile")) kind = "tel";
            else if (tp === "email" || hint.includes("email")) kind = "email";
            else if (tp === "number" || hint.includes("totp") || hint.includes("pin") || hint.includes("code") || hint.includes("otp") || (el.inputMode || "") === "numeric") kind = "numeric";
            const msgParts = [h1t, dt && dt !== h1t ? dt.slice(0, 140) : "", lbl && !h1t.includes(lbl) ? lbl : ""].filter(Boolean);
            return {found: true, kind, message: msgParts.join(" — ").slice(0, 240)};
        }
        return {found: false};
    }"""

    async def _inspect_post_login_state_unlocked(self, plat: str) -> Dict[str, Any]:
        page = self._active_page()
        if await self._is_platform_authenticated_unlocked(plat):
            return await self._finalize_connected_unlocked(plat)

        cur_url = (page.url or "") if page else ""
        if "/signin/rejected" in cur_url:
            return {
                "state": "error",
                "platform": plat,
                "message": "انتهت مهلة محاولة التحقق السابقة — اضغط (دخول تلقائي) بالأسفل للمحاولة من جديد واختيار رمز SMS أو الإشعار.",
            }

        # Check OAuth consent buttons on Google
        if "accounts.google.com" in cur_url and page:
            clicked = await self._click_first(
                page,
                [
                    'button:has-text("Continue")',
                    'button:has-text("متابعة")',
                    'button:has-text("Allow")',
                    'button:has-text("سماح")',
                ],
                timeout_ms=2000,
            )
            if clicked:
                await asyncio.sleep(3.2)
                if await self._is_platform_authenticated_unlocked(plat):
                    return await self._finalize_connected_unlocked(plat)
                page = self._active_page()
                cur_url = (page.url or "") if page else ""

        # Check human/captcha dialogs (never auto-solved — expose for manual completion)
        if page:
            try:
                has_captcha = await page.evaluate(
                    """() => {
                        const sel = '[id*="captcha" i], .captcha_verify_container, iframe[src*="captcha" i], iframe[src*="recaptcha" i], iframe[title*="challenge" i]';
                        return [...document.querySelectorAll(sel)].some(el => el.offsetParent !== null);
                    }"""
                )
                if has_captcha:
                    return {
                        "state": "need_human_check",
                        "platform": plat,
                        "can_try_another_way": ("accounts.google.com" in cur_url and "/challenge" in cur_url),
                        "message": "طلب الموقع تحققاً بشرياً إضافياً — أكمله بلمسة واحدة في المربع أدناه ثم اضغط (حفظ الجلسة الآن)، أو جرّب طريقة الدخول الأخرى.",
                    }
            except Exception:
                pass

        # Auto-click Google "Send SMS Code" confirmation screen (/challenge/ipp or /challenge/iap) if no input visible yet
        if page and "accounts.google.com" in cur_url:
            try:
                inp_info = await page.evaluate(self.UNIVERSAL_CHALLENGE_INPUT_JS)
                if not inp_info.get("found"):
                    send_clicked = await self._click_first(
                        page,
                        [
                            'button:has-text("إرسال")',
                            'button:has-text("Send")',
                            'button:has-text("الحصول على رمز")',
                            'button:has-text("Get a verification code")',
                        ],
                        timeout_ms=1500,
                    )
                    if send_clicked:
                        await asyncio.sleep(2.6)
                        if await self._is_platform_authenticated_unlocked(plat):
                            return await self._finalize_connected_unlocked(plat)
                        page = self._active_page()
                        cur_url = (page.url or "") if page else ""
            except Exception:
                pass

        # Universal native input check across Google /challenge/*, Suno, TikTok, Instagram
        if page:
            try:
                inp_info = await page.evaluate(self.UNIVERSAL_CHALLENGE_INPUT_JS)
                if inp_info.get("found"):
                    return {
                        "state": "need_otp",
                        "platform": plat,
                        "input_kind": inp_info.get("kind", "numeric"),
                        "can_try_another_way": ("accounts.google.com" in cur_url),
                        "message": inp_info.get("message") or "أدخل رمز التحقق المطلوب:",
                    }
            except Exception:
                pass

        # Check multi-box OTP (Suno 6 single-char inputs etc.)
        otp_multi = await self._wait_visible(
            page,
            ['input[maxlength="1"]', 'input[autocomplete="one-time-code"]', 'input[inputmode="numeric"]'],
            timeout_sec=0.8,
        )
        if otp_multi is not None:
            return {
                "state": "need_otp",
                "platform": plat,
                "input_kind": "numeric",
                "can_try_another_way": ("accounts.google.com" in cur_url),
                "message": "أدخل رمز التحقق المكوّن من 6 أرقام:",
            }

        # Check Google Challenge Method Chooser (/challenge/selection)
        if page and "accounts.google.com" in cur_url:
            try:
                choices = await page.evaluate(self.GOOGLE_CHALLENGE_LIST_JS)
                if isinstance(choices, list) and choices:
                    return {
                        "state": "need_challenge_choice",
                        "platform": plat,
                        "choices": choices,
                        "message": "اختر طريقة التحقق الأمني من Google بلمسة واحدة:",
                    }
            except Exception:
                pass

        # Check Google device prompt ("Tap Yes on your phone" / 2-digit number)
        if page and "accounts.google.com" in cur_url:
            try:
                prompt_info = await page.evaluate(
                    """() => {
                        const body = (document.body ? document.body.innerText : "") || "";
                        const isPrompt = /تحقّق من هاتفك|تحقق من هاتفك|تأكيد هويتك|إشعار|هاتفك|جهازك|Gmail|Check your phone|Tap Yes|انقر على "نعم"|افتح تطبيق|رقم التحقق/i.test(body);
                        const samp = document.querySelector("samp");
                        let num = samp ? (samp.innerText || "").trim() : "";
                        if (!num) {
                            const ill = document.querySelector('[data-illustration], [role="heading"] + div');
                            const m = (ill ? ill.innerText : "").match(/\\b(\\d{1,3})\\b/);
                            if (m) num = m[1];
                        }
                        if (!num) {
                            const m2 = body.match(/\\b(\\d{2})\\b/);
                            if (isPrompt && m2) num = m2[1];
                        }
                        return {isPrompt, num, body: body.slice(0, 600)};
                    }"""
                )
                if prompt_info.get("isPrompt"):
                    num = str(prompt_info.get("num") or "").strip()
                    self._start_bg_poll(plat)
                    msg = "افتح إشعار Google على جوالك واضغط (نعم)" + (f" ثم اختر الرقم {num}" if num else "")
                    return {
                        "state": "need_phone_approval",
                        "platform": plat,
                        "challenge_number": num,
                        "can_try_another_way": True,
                        "message": msg,
                    }
            except Exception:
                pass

        # Extract any visible site error text
        err_text = ""
        if page:
            try:
                err_text = await page.evaluate(
                    """() => {
                        const cands = [...document.querySelectorAll('[aria-live="assertive"], [role="alert"], [data-e2e="error-msg"], #slfErrorAlert')];
                        for (const el of cands) {
                            const t = (el.innerText || "").trim();
                            if (t && el.offsetParent !== null) return t.slice(0, 220);
                        }
                        return "";
                    }"""
                )
            except Exception:
                pass

        return {
            "state": "error",
            "platform": plat,
            "can_try_another_way": ("accounts.google.com" in cur_url and "/challenge" in cur_url),
            "message": err_text or "لم يكتمل تسجيل الدخول بعد — راجع البيانات أو اختر طريقة تحقق أخرى.",
        }

    def _start_bg_poll(self, plat: str) -> None:
        if self._poll_task:
            self._poll_task.cancel()

        async def _runner() -> None:
            for _ in range(80):
                await asyncio.sleep(1.5)
                async with self._lock:
                    if self._platform != plat or not self._context:
                        return
                    if await self._is_platform_authenticated_unlocked(plat):
                        await self._finalize_connected_unlocked(plat)
                        return

        self._poll_task = asyncio.create_task(_runner())

    async def _perform_google_signin_unlocked(
        self, plat: str, identifier: str, password: str
    ) -> Dict[str, Any]:
        page = self._active_page()
        if await self._is_platform_authenticated_unlocked(plat):
            return await self._finalize_connected_unlocked(plat)

        # Wait for account tile chooser OR email input OR immediate target redirect
        deadline = asyncio.get_event_loop().time() + 10.0
        email_loc = None
        while asyncio.get_event_loop().time() < deadline:
            page = self._active_page()
            if await self._is_platform_authenticated_unlocked(plat):
                return await self._finalize_connected_unlocked(plat)

            if page:
                # Account chooser tile if Google remembers an account
                tiles = page.locator("div[data-identifier]")
                if await tiles.count():
                    if identifier:
                        exact = page.locator(f'div[data-identifier="{identifier}"]')
                        if await exact.count() and await exact.first.is_visible():
                            await exact.first.click()
                            await asyncio.sleep(2.5)
                            break
                    elif not identifier:
                        await tiles.first.click()
                        await asyncio.sleep(2.5)
                        break

                for sel in ("input#identifierId", 'input[name="identifier"]', 'input[type="email"]'):
                    loc = page.locator(sel).first
                    if await loc.count() and await loc.is_visible():
                        email_loc = loc
                        break
                if email_loc:
                    break
            await asyncio.sleep(0.3)

        if email_loc is not None:
            if not identifier:
                return {"state": "error", "platform": plat, "message": "أدخل البريد الإلكتروني لحساب Google."}
            await email_loc.click()
            await email_loc.fill(identifier)
            clicked = await self._click_first(
                page, ["#identifierNext", 'button:has-text("التالي")', 'button:has-text("Next")']
            )
            if not clicked:
                await page.keyboard.press("Enter")
            await asyncio.sleep(2.5)

            page = self._active_page()
            pass_check = await self._wait_visible(
                page, ['input[name="Passwd"]', 'input[type="password"]'], timeout_sec=6.0
            )
            if pass_check is None:
                return await self._inspect_post_login_state_unlocked(plat)

        page = self._active_page()
        pass_loc = await self._wait_visible(
            page, ['input[name="Passwd"]', 'input[type="password"]'], timeout_sec=4.0
        )
        if pass_loc is not None:
            if not password:
                return {"state": "need_password", "platform": plat, "message": "أدخل كلمة مرور حساب Google:"}
            await pass_loc.click()
            await pass_loc.fill(password)
            password = ""
            clicked = await self._click_first(
                page, ["#passwordNext", 'button:has-text("التالي")', 'button:has-text("Next")']
            )
            if not clicked:
                await page.keyboard.press("Enter")
            await asyncio.sleep(3.8)

        password = ""
        return await self._inspect_post_login_state_unlocked(plat)

    async def start_login(
        self, platform: str, method: str, identifier: str, password: str
    ) -> Dict[str, Any]:
        if platform not in ACCOUNTS:
            raise ValueError("Unsupported platform")
        ident = (identifier or "").strip()
        pwd = password or ""
        password = ""

        async with self._lock:
            page = await self._open_fresh_context_unlocked(platform)
            try:
                if method == "google_reuse":
                    if not await self._preload_google_sso_unlocked():
                        return {
                            "state": "error",
                            "platform": platform,
                            "message": "سجّل دخول يوتيوب (Google) أولاً، أو استخدم خيار Google بالبريد وكلمة السر.",
                        }

                if platform == "youtube":
                    await page.goto(ACCOUNTS["youtube"]["url"], wait_until="domcontentloaded", timeout=35000)
                    await asyncio.sleep(1.5)
                    res = await self._perform_google_signin_unlocked("youtube", ident, pwd)
                    pwd = ""
                    return res

                if platform == "suno":
                    await page.goto(ACCOUNTS["suno"]["url"], wait_until="domcontentloaded", timeout=35000)
                    await asyncio.sleep(2.2)
                    if await self._is_platform_authenticated_unlocked("suno"):
                        return await self._finalize_connected_unlocked("suno")

                    if method in ("google", "google_reuse"):
                        clicked = await self._click_first(page, ['button:has-text("Continue with Google")'])
                        if not clicked:
                            return {"state": "error", "platform": "suno", "message": "تعذر العثور على زر Google في Suno."}
                        for _ in range(20):
                            await asyncio.sleep(0.5)
                            p = self._active_page()
                            if await self._is_platform_authenticated_unlocked("suno"):
                                return await self._finalize_connected_unlocked("suno")
                            if p and "accounts.google.com" in (p.url or ""):
                                break
                        res = await self._perform_google_signin_unlocked("suno", ident, pwd)
                        pwd = ""
                        return res

                    if method == "phone":
                        if not ident:
                            return {"state": "error", "platform": "suno", "message": "أدخل رقم الجوال."}
                        norm_phone = ident
                        if norm_phone.startswith("05") and len(norm_phone) == 10 and norm_phone.isdigit():
                            norm_phone = "+966" + norm_phone[1:]
                        await self._click_first(page, ['button:has-text("Use phone instead")'])
                        tel_loc = await self._wait_visible(page, ['input[type="tel"]'], timeout_sec=5.0)
                        if tel_loc is None:
                            return {"state": "error", "platform": "suno", "message": "تعذر فتح خانة رقم الجوال في Suno."}
                        await tel_loc.fill(norm_phone)
                        await self._click_first(page, ['button:has-text("Continue")', 'button[type="submit"]'])
                        await asyncio.sleep(2.5)
                        return await self._inspect_post_login_state_unlocked("suno")

                    # Suno email
                    if not ident:
                        return {"state": "error", "platform": "suno", "message": "أدخل البريد الإلكتروني لحساب Suno."}
                    await self._click_first(page, ['button:has-text("Alternative options")'])
                    await asyncio.sleep(0.8)
                    em_loc = await self._wait_visible(
                        page, ['input[type="email"]', 'input[name="identifier"]'], timeout_sec=5.0
                    )
                    if em_loc is None:
                        return {"state": "error", "platform": "suno", "message": "تعذر العثور على خانة البريد في Suno."}
                    await em_loc.fill(ident)
                    await self._click_first(page, ['button:has-text("Continue")', 'button[type="submit"]'])
                    await asyncio.sleep(2.5)
                    pass_loc = await self._wait_visible(page, ['input[type="password"]'], timeout_sec=2.0)
                    if pass_loc is not None:
                        if not pwd:
                            return {"state": "need_password", "platform": "suno", "message": "أدخل كلمة مرور حساب Suno:"}
                        await pass_loc.fill(pwd)
                        pwd = ""
                        await self._click_first(page, ['button:has-text("Continue")', 'button[type="submit"]'])
                        await asyncio.sleep(3.5)
                    pwd = ""
                    return await self._inspect_post_login_state_unlocked("suno")

                if platform == "tiktok":
                    if method in ("google", "google_reuse"):
                        await page.goto("https://www.tiktok.com/login", wait_until="domcontentloaded", timeout=35000)
                        await asyncio.sleep(2.2)
                        if await self._is_platform_authenticated_unlocked("tiktok"):
                            return await self._finalize_connected_unlocked("tiktok")
                        await self._click_first(
                            page,
                            [
                                'div[role="link"]:has-text("Google")',
                                'div:has-text("Continue with Google")',
                                'div:has-text("المتابعة باستخدام Google")',
                            ],
                        )
                        for _ in range(20):
                            await asyncio.sleep(0.5)
                            p = self._active_page()
                            if await self._is_platform_authenticated_unlocked("tiktok"):
                                return await self._finalize_connected_unlocked("tiktok")
                            if p and "accounts.google.com" in (p.url or ""):
                                break
                        res = await self._perform_google_signin_unlocked("tiktok", ident, pwd)
                        pwd = ""
                        return res

                    if method == "phone":
                        if not ident:
                            return {"state": "error", "platform": "tiktok", "message": "أدخل رقم الجوال."}
                        await page.goto(
                            "https://www.tiktok.com/login/phone-or-email/phone",
                            wait_until="domcontentloaded",
                            timeout=35000,
                        )
                        await asyncio.sleep(2.0)
                        tel_loc = await self._wait_visible(
                            page, ['input[name="mobile"]', 'input[type="tel"]', 'input[type="text"]'], timeout_sec=6.0
                        )
                        if tel_loc is None:
                            return {"state": "error", "platform": "tiktok", "message": "تعذر فتح نموذج الجوال في تيك توك."}
                        await tel_loc.click()
                        await tel_loc.press_sequentially(ident, delay=20)
                        await self._click_first(
                            page,
                            ['button[data-e2e="send-code-button"]', 'button:has-text("إرسال الرمز")', 'button:has-text("Send code")'],
                        )
                        await asyncio.sleep(3.0)
                        return await self._inspect_post_login_state_unlocked("tiktok")

                    # TikTok email/username + password
                    await page.goto(ACCOUNTS["tiktok"]["url"], wait_until="domcontentloaded", timeout=35000)
                    await asyncio.sleep(2.2)
                    if await self._is_platform_authenticated_unlocked("tiktok"):
                        return await self._finalize_connected_unlocked("tiktok")
                    if not ident or not pwd:
                        return {"state": "error", "platform": "tiktok", "message": "أدخل اسم المستخدم/البريد وكلمة المرور."}
                    u_loc = await self._wait_visible(
                        page, ['input[name="username"]', 'input[type="text"]'], timeout_sec=7.0
                    )
                    p_loc = await self._wait_visible(page, ['input[type="password"]'], timeout_sec=4.0)
                    if u_loc is None or p_loc is None:
                        return {"state": "error", "platform": "tiktok", "message": "تعذر تحميل نموذج دخول تيك توك."}
                    await u_loc.click()
                    await u_loc.fill("")
                    await u_loc.press_sequentially(ident, delay=18)
                    await p_loc.click()
                    await p_loc.fill("")
                    await p_loc.press_sequentially(pwd, delay=18)
                    pwd = ""
                    await asyncio.sleep(0.5)
                    clicked = await self._click_first(
                        page,
                        [
                            'button[data-e2e="login-button"]',
                            'button[type="submit"]',
                            'button:has-text("تسجيل الدخول")',
                            'button:has-text("Log in")',
                        ],
                    )
                    if not clicked:
                        await page.keyboard.press("Enter")
                    await asyncio.sleep(4.2)
                    return await self._inspect_post_login_state_unlocked("tiktok")

                # instagram (root https://www.instagram.com/ — NOT /accounts/login/)
                await page.goto(ACCOUNTS["instagram"]["url"], wait_until="domcontentloaded", timeout=35000)
                await asyncio.sleep(2.5)
                if await self._is_platform_authenticated_unlocked("instagram"):
                    return await self._finalize_connected_unlocked("instagram")

                await self._click_first(
                    page,
                    ['button:has-text("Allow all cookies")', 'button:has-text("السماح")', 'button:has-text("قبول")'],
                    timeout_ms=1200,
                )
                if not ident or not pwd:
                    return {"state": "error", "platform": "instagram", "message": "أدخل اسم المستخدم وكلمة المرور."}

                u_loc = await self._wait_visible(
                    page, ['input[name="username"]', 'input[name="email"]', 'input[type="text"]'], timeout_sec=7.0
                )
                p_loc = await self._wait_visible(
                    page, ['input[name="password"]', 'input[name="pass"]', 'input[type="password"]'], timeout_sec=4.0
                )
                if u_loc is None or p_loc is None:
                    return {"state": "error", "platform": "instagram", "message": "تعذر تحميل نموذج إنستغرام."}

                await u_loc.click()
                await u_loc.fill("")
                await u_loc.press_sequentially(ident, delay=18)
                await p_loc.click()
                await p_loc.fill("")
                await p_loc.press_sequentially(pwd, delay=18)
                pwd = ""
                await asyncio.sleep(0.4)
                clicked = await self._click_first(
                    page,
                    [
                        'button[type="submit"]',
                        'div[role="button"]:has-text("تسجيل الدخول")',
                        'div[role="button"]:has-text("Log in")',
                        'button:has-text("تسجيل الدخول")',
                        'button:has-text("Log in")',
                    ],
                )
                if not clicked:
                    await page.keyboard.press("Enter")
                await asyncio.sleep(4.5)
                return await self._inspect_post_login_state_unlocked("instagram")
            finally:
                pwd = ""

    async def submit_verification_step(self, platform: str, value: str) -> Dict[str, Any]:
        val = (value or "").strip()
        if not val:
            return {"state": "error", "platform": platform, "message": "أدخل الرمز المطلوب أولاً."}
        async with self._lock:
            if not self._context or self._platform != platform:
                return {"state": "error", "platform": platform, "message": "لا توجد جلسة نشطة — أعد الضغط على دخول."}
            page = self._active_page()
            if page is None:
                return {"state": "error", "platform": platform, "message": "الصفحة مغلقة — أعد المحاولة."}

            # Handle single/multi-box OTP step OR Google recovery phone/email/PIN/password
            single_boxes = page.locator('input[maxlength="1"]')
            if await single_boxes.count() >= 4 and await single_boxes.first.is_visible():
                await single_boxes.first.click()
                await page.keyboard.type(val, delay=35)
            else:
                target = await self._wait_visible(
                    page,
                    [
                        "input#totpPin",
                        "input#idvPin",
                        "input#phoneNumberId",
                        "input#knowledge-preregistered-email-response",
                        'input[name="totpPin"]',
                        'input[name="Pin"]',
                        'input[name="verificationCode"]',
                        'input[name="security_code"]',
                        'input[autocomplete="one-time-code"]',
                        'input[inputmode="numeric"]',
                        'input[type="password"]',
                        'input[type="tel"]',
                        'input[type="email"]',
                        'input[type="number"]',
                        'input[type="text"]:not(#identifierId):not([name="identifier"])',
                    ],
                    timeout_sec=3.0,
                )
                if target is None:
                    return {"state": "error", "platform": platform, "message": "لم يظهر حقل الإدخال — اختر طريقة تحقق أخرى أو افتح المعاينة."}
                await target.click()
                await target.fill(val)

            val = ""
            clicked = await self._click_first(
                page,
                [
                    'button:has-text("تأكيد")',
                    'button:has-text("التالي")',
                    'button:has-text("إرسال")',
                    'button:has-text("Confirm")',
                    'button:has-text("Verify")',
                    'button:has-text("Continue")',
                    'button:has-text("Submit")',
                    'button:has-text("Next")',
                    'button:has-text("Send")',
                    'div[role="button"]:has-text("تأكيد")',
                    'div[role="button"]:has-text("Confirm")',
                    'button[type="submit"]',
                ],
                timeout_ms=2000,
            )
            if not clicked:
                await page.keyboard.press("Enter")
            await asyncio.sleep(4.0)
            return await self._inspect_post_login_state_unlocked(platform)

    async def choose_challenge_option(self, platform: str, index: int) -> Dict[str, Any]:
        async with self._lock:
            if not self._context or self._platform != platform:
                return {"state": "error", "platform": platform, "message": "لا توجد جلسة نشطة — أعد الضغط على دخول."}
            page = self._active_page()
            if page is None:
                return {"state": "error", "platform": platform, "message": "الصفحة مغلقة — أعد المحاولة."}

            await page.evaluate(self.GOOGLE_CHALLENGE_LIST_JS)
            choice_loc = page.locator(f'[data-turath-choice="{int(index)}"]').first
            if not await choice_loc.count() or not await choice_loc.is_visible():
                return await self._inspect_post_login_state_unlocked(platform)
            await choice_loc.click(timeout=3000)
            await asyncio.sleep(2.8)

            page = self._active_page()
            if page and "accounts.google.com" in (page.url or ""):
                inp_info = await page.evaluate(self.UNIVERSAL_CHALLENGE_INPUT_JS)
                if not inp_info.get("found"):
                    sent = await self._click_first(
                        page,
                        [
                            'button:has-text("إرسال")',
                            'button:has-text("Send")',
                            'button:has-text("الحصول على رمز")',
                            'button:has-text("Get a verification code")',
                        ],
                        timeout_ms=1500,
                    )
                    if sent:
                        await asyncio.sleep(2.5)
            return await self._inspect_post_login_state_unlocked(platform)

    async def try_another_way(self, platform: str) -> Dict[str, Any]:
        async with self._lock:
            if not self._context or self._platform != platform:
                return {"state": "error", "platform": platform, "message": "لا توجد جلسة نشطة — أعد الضغط على دخول."}
            page = self._active_page()
            if page is None:
                return {"state": "error", "platform": platform, "message": "الصفحة مغلقة — أعد المحاولة."}

            await self._click_first(
                page,
                [
                    'button:has-text("تجربة طريقة أخرى")',
                    'button:has-text("Try another way")',
                    'span:has-text("تجربة طريقة أخرى")',
                    'span:has-text("Try another way")',
                    'a:has-text("تجربة طريقة أخرى")',
                    'a:has-text("Try another way")',
                ],
                timeout_ms=2500,
            )
            await asyncio.sleep(2.6)
            return await self._inspect_post_login_state_unlocked(platform)

    async def poll_login_state(self, platform: str) -> Dict[str, Any]:
        async with self._lock:
            if not self._context or self._platform != platform:
                return {"state": "pending", "platform": platform, "status": _load_status()}
            page = self._active_page()
            if await self._is_platform_authenticated_unlocked(platform):
                return await self._finalize_connected_unlocked(platform)
            if page and "accounts.google.com" in (page.url or ""):
                clicked = await self._click_first(
                    page,
                    [
                        'button:has-text("Continue")',
                        'button:has-text("متابعة")',
                        'button:has-text("Allow")',
                        'button:has-text("سماح")',
                    ],
                    timeout_ms=1000,
                )
                if clicked:
                    await asyncio.sleep(2.5)
                    if await self._is_platform_authenticated_unlocked(platform):
                        return await self._finalize_connected_unlocked(platform)
            return {"state": "pending", "platform": platform, "status": _load_status()}

    async def capture_snapshot_on_demand(self, platform: Optional[str] = None) -> Dict[str, Any]:
        async with self._lock:
            if platform and (self._context is None or self._platform != platform):
                if platform in ACCOUNTS:
                    page = await self._open_fresh_context_unlocked(platform)
                    await page.goto(ACCOUNTS[platform]["url"], wait_until="domcontentloaded", timeout=30000)
                    await asyncio.sleep(1.5)
            page = self._active_page()
            if page is None:
                raise HTTPException(status_code=503, detail="لا توجد صفحة نشطة للمعاينة حالياً")
            jpg = await page.screenshot(type="jpeg", quality=62)
            return {
                "img": base64.b64encode(jpg).decode("ascii"),
                "url": page.url or "",
                "platform": self._platform,
                "w": VIEWPORT_W,
                "h": VIEWPORT_H,
            }

    async def perform_manual_action(self, payload: Dict[str, Any]) -> None:
        kind = str(payload.get("type") or "")
        async with self._lock:
            page = self._active_page()
            if page is None:
                return
            if kind == "click":
                x = max(0, min(VIEWPORT_W - 1, float(payload.get("x", 0))))
                y = max(0, min(VIEWPORT_H - 1, float(payload.get("y", 0))))
                await page.mouse.click(x, y)
            elif kind == "scroll":
                await page.mouse.wheel(0, float(payload.get("dy", 260)))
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
                elif key in ("Enter", "Backspace", "Tab"):
                    await page.keyboard.press(key)
            elif kind == "nav" and payload.get("cmd") == "reload":
                await page.reload(wait_until="domcontentloaded", timeout=20000)

    async def force_save_session(self) -> Dict[str, Any]:
        async with self._lock:
            if not self._context:
                raise RuntimeError("افتح حساباً وسجل الدخول أولاً قبل الحفظ.")
            return await self._finalize_connected_unlocked(self._platform)


auto_login = AutoLoginEngine()
_bg_tasks: List[asyncio.Task[Any]] = []


async def _telegram_bot_loop() -> None:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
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
        except Exception:
            await asyncio.sleep(5.0)


def _check_auth(request: Request) -> None:
    q_key = (request.query_params.get("k") or "").strip()
    c_key = (request.cookies.get(BRIDGE_COOKIE) or "").strip()
    if secrets.compare_digest(q_key, BRIDGE_KEY) or secrets.compare_digest(c_key, BRIDGE_KEY):
        return
    raise HTTPException(status_code=401, detail="Unauthorized bridge request")


app = FastAPI(title="TURATH Native Mobile Login Bridge", version="2.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.on_event("startup")
async def _on_startup() -> None:
    hydrate_env_from_vault()
    yt_raw = os.getenv("YOUTUBE_COOKIES_JSON", "").strip()
    if yt_raw and not GOOGLE_SSO_PATH.exists():
        try:
            yt_state = json.loads(yt_raw)
            cookies = yt_state.get("cookies", []) if isinstance(yt_state, dict) else []
            g_cookies = [c for c in cookies if isinstance(c, dict) and "google." in str(c.get("domain", ""))]
            if any(c.get("name") == "SID" and c.get("value") for c in g_cookies):
                GOOGLE_SSO_PATH.write_text(json.dumps(g_cookies), encoding="utf-8")
                os.chmod(GOOGLE_SSO_PATH, 0o600)
        except Exception:
            pass
    await sync_status_from_github_secrets()
    _bg_tasks.append(asyncio.create_task(_telegram_bot_loop()))


@app.on_event("shutdown")
async def _on_shutdown() -> None:
    for t in _bg_tasks:
        t.cancel()
    await auto_login.shutdown()


class LoginReq(BaseModel):
    platform: str
    method: str = "default"
    identifier: str = ""
    password: str = ""


class VerifyReq(BaseModel):
    platform: str
    code: str


class ChallengeChoiceReq(BaseModel):
    platform: str
    index: int


class TryAnotherWayReq(BaseModel):
    platform: str


class AutopilotReq(BaseModel):
    enabled: bool


BRIDGE_HTML = """<!DOCTYPE html>
<html lang="ar" dir="rtl">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0, viewport-fit=cover" />
  <meta name="theme-color" content="#0e1013" />
  <title>تسجيل الدخول الفوري الآمن — الجوال فقط</title>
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
      --muted: #a39e94;
      --brass: #d4a24c;
      --green: #24a96c;
      --red: #df5858;
    }
    * { box-sizing: border-box; }
    html, body {
      margin: 0; padding: 0; width: 100%; overflow-x: hidden;
      background: var(--bg); color: var(--ink);
      font-family: "Cairo", "Segoe UI", sans-serif;
      font-size: 16px; line-height: 1.55;
      -webkit-tap-highlight-color: transparent;
    }
    .wrap {
      max-width: 460px; margin: 0 auto; padding: 14px 12px 48px;
      display: flex; flex-direction: column; gap: 12px;
    }
    .card {
      background: var(--surface); border: 1px solid var(--line);
      border-radius: 16px; padding: 16px;
      display: flex; flex-direction: column; gap: 12px;
    }
    h1 { margin: 0; font-size: 1.16rem; font-weight: 800; }
    h2 { margin: 0; font-size: 1.02rem; font-weight: 800; }
    .sub { margin: 0; font-size: 0.88rem; color: var(--muted); }
    .tip {
      padding: 10px 12px; border-radius: 12px;
      background: rgba(212, 162, 76, 0.1); border: 1px solid rgba(212, 162, 76, 0.28);
      font-size: 0.86rem; color: var(--ink);
    }
    .acc-list { display: flex; flex-direction: column; gap: 8px; }
    .acc-btn {
      width: 100%; min-height: 54px; padding: 10px 14px;
      border-radius: 12px; border: 1px solid var(--line);
      background: var(--elev); color: var(--ink); font-family: inherit;
      display: flex; align-items: center; justify-content: space-between; gap: 10px;
      cursor: pointer; text-align: right;
    }
    .acc-btn.active { border-color: var(--brass); background: #262219; }
    .acc-meta strong { display: block; font-size: 1rem; font-weight: 800; }
    .acc-meta span { font-size: 0.82rem; color: var(--muted); direction: ltr; display: inline-block; }
    .badge {
      padding: 4px 11px; border-radius: 999px; font-size: 0.8rem; font-weight: 700;
      background: rgba(212, 162, 76, 0.16); color: var(--brass); white-space: nowrap;
    }
    .badge.ok { background: rgba(36, 169, 108, 0.18); color: var(--green); }
    .methods { display: flex; flex-wrap: wrap; gap: 6px; }
    .m-pill {
      padding: 8px 12px; border-radius: 10px; border: 1px solid var(--line);
      background: var(--elev); color: var(--muted); font-family: inherit;
      font-size: 0.86rem; font-weight: 700; cursor: pointer;
    }
    .m-pill.active { background: #262219; color: var(--brass); border-color: var(--brass); }
    .field { display: flex; flex-direction: column; gap: 6px; }
    .field label { font-size: 0.9rem; font-weight: 700; color: var(--ink); }
    .in-row { display: flex; gap: 8px; align-items: center; }
    input.native-in {
      width: 100%; min-height: 52px; padding: 10px 14px;
      border-radius: 12px; border: 1px solid var(--line);
      background: var(--bg); color: var(--ink);
      font-family: inherit; font-size: 1.02rem;
    }
    input.native-in:focus { outline: 2px solid var(--brass); border-color: transparent; }
    .eye-btn {
      min-width: 52px; min-height: 52px; border-radius: 12px;
      border: 1px solid var(--line); background: var(--elev); color: var(--ink);
      font-size: 1.1rem; cursor: pointer;
    }
    .btn {
      width: 100%; min-height: 54px; padding: 12px 16px;
      border-radius: 12px; border: 1px solid var(--line);
      background: var(--elev); color: var(--ink);
      font-family: inherit; font-size: 1rem; font-weight: 800; cursor: pointer;
    }
    .btn:disabled { opacity: 0.6; cursor: wait; }
    .btn-brass { background: var(--brass); color: #14110b; border-color: transparent; }
    .btn-green { background: var(--green); color: #09130d; border-color: transparent; }
    .msg-box {
      padding: 12px 14px; border-radius: 12px; font-size: 0.92rem; font-weight: 700;
      display: none;
    }
    .msg-box.ok { display: block; background: rgba(36, 169, 108, 0.16); color: #7ae5b1; border: 1px solid rgba(36, 169, 108, 0.4); }
    .msg-box.err { display: block; background: rgba(223, 88, 88, 0.16); color: #ffb3b3; border: 1px solid rgba(223, 88, 88, 0.4); }
    .msg-box.info { display: block; background: rgba(212, 162, 76, 0.14); color: var(--brass); border: 1px solid rgba(212, 162, 76, 0.35); }
    .step2 {
      padding: 14px; border-radius: 14px; background: var(--elev);
      border: 1px solid var(--brass); display: none; flex-direction: column; gap: 10px;
    }
    .challenge-num {
      font-size: 2.2rem; font-weight: 800; text-align: center;
      color: var(--brass); letter-spacing: 3px;
      padding: 8px; border-radius: 12px; background: var(--bg);
    }
    details.drawer {
      background: var(--elev); border: 1px solid var(--line);
      border-radius: 14px; padding: 10px 14px;
    }
    details.drawer summary {
      font-size: 0.92rem; font-weight: 700; color: var(--muted); cursor: pointer;
      list-style: none;
    }
    .snap-wrap {
      margin-top: 10px; border-radius: 10px; overflow: hidden;
      border: 1px solid var(--line); background: #000;
    }
    #snap-img { width: 100%; height: auto; display: block; touch-action: manipulation; }
    .mini-row { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; margin-top: 8px; }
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
    a.btn-link {
      text-decoration: none; display: flex; align-items: center; justify-content: center;
    }
  </style>
</head>
<body>
  <main class="wrap">
    <section class="card">
      <h1>تسجيل الدخول السريع بالحسابات الأربعة</h1>
      <div class="tip">
        🔑 لاستخدام كلمات السر المخزّنة في Google Chrome على جوالك: اضغط خانة كلمة السر بالأسفل ثم المس أيقونة المفتاح (🔑) أعلى لوحة المفاتيح واختر حسابك ببصمتك فوراً.
      </div>
      <div id="acc-list" class="acc-list"></div>
    </section>

    <section class="card">
      <h2 id="form-title">الدخول لحساب YouTube</h2>
      <p id="form-sub" class="sub">يتم الدخول تلقائياً وتشفير الجلسة إلى GitHub Secrets فوراً بدون حفظ أي كلمة مرور.</p>

      <button id="btn-google-reuse" class="btn btn-green" type="button" style="display:none;">
        ⚡ دخول فوري بنفس حساب Google المسجّل (بضغطة واحدة)
      </button>

      <div id="methods-bar" class="methods"></div>

      <form id="native-login-form" autocomplete="on" action="javascript:void(0)" style="display:flex;flex-direction:column;gap:12px;">
        <div class="field">
          <label id="lbl-username" for="in-username">البريد الإلكتروني أو اسم المستخدم</label>
          <input id="in-username" name="username" class="native-in" type="text" autocomplete="username" autocapitalize="none" spellcheck="false" dir="ltr" placeholder="name@gmail.com" />
        </div>

        <div id="pass-wrap" class="field">
          <label for="in-password">كلمة المرور (تقبل تعبئة كروم التلقائية 🔑)</label>
          <div class="in-row">
            <input id="in-password" name="password" class="native-in" type="password" autocomplete="current-password" dir="ltr" placeholder="••••••••" />
            <button id="btn-eye" class="eye-btn" type="button" aria-label="إظهار أو إخفاء كلمة المرور">👁️</button>
          </div>
        </div>

        <button id="btn-auto-login" class="btn btn-brass" type="submit">🚀 دخول تلقائي وتشفير الجلسة في GitHub</button>
      </form>

      <div id="status-msg" class="msg-box"></div>

      <div id="step2-box" class="step2">
        <strong id="step2-title">أدخل رمز التحقق:</strong>
        <div id="challenge-num" class="challenge-num" style="display:none;"></div>
        <div id="choices-wrap" style="display:none;flex-direction:column;gap:8px;"></div>
        <div id="otp-form-wrap" style="display:flex;flex-direction:column;gap:8px;">
          <input id="in-otp" class="native-in" type="text" inputmode="numeric" autocomplete="one-time-code" dir="ltr" placeholder="أدخل الرمز هنا..." />
          <button id="btn-verify-step" class="btn btn-green" type="button">✅ تأكيد الرمز وحفظ الجلسة</button>
        </div>
        <button id="btn-another-way" class="btn" type="button" style="display:none;min-height:46px;font-size:0.9rem;">🔄 استبدال هذه الطريقة برسالة SMS أو خيار تحقق آخر</button>
      </div>

      <details id="manual-drawer" class="drawer">
        <summary>معاينة شاشة المتصفح عند الحاجة (لا تستهلك إنترنت عند إغلاقها)</summary>
        <div class="snap-wrap">
          <img id="snap-img" alt="لقطة المتصفح" />
        </div>
        <div style="display:flex;flex-direction:column;gap:8px;margin-top:8px;">
          <input id="snap-text" class="native-in" type="text" dir="auto" autocomplete="off" placeholder="⌨️ اكتب هنا لإرسال النص للخانة التي ضغطتها في الشاشة..." />
          <button id="btn-snap-send" class="btn btn-brass" type="button" style="min-height:46px;font-size:0.92rem;">إرسال النص ومتابعة ↵</button>
        </div>
        <div class="mini-row">
          <button id="btn-snap-refresh" class="btn" type="button" style="min-height:42px;font-size:0.86rem;">↺ تحديث اللقطة</button>
          <button id="btn-snap-scroll" class="btn" type="button" style="min-height:42px;font-size:0.86rem;">⬇ تمرير للأسفل</button>
          <button id="btn-snap-tab" class="btn" type="button" style="min-height:42px;font-size:0.86rem;">Tab ⇥</button>
          <button id="btn-snap-del" class="btn" type="button" style="min-height:42px;font-size:0.86rem;">مسح ⌫</button>
        </div>
        <button id="btn-force-save" class="btn btn-green" type="button" style="margin-top:8px;min-height:48px;">✅ أتممت الخطوة — احفظ الجلسة الآن</button>
      </details>
    </section>

    <section class="card">
      <button id="btn-produce-now" class="btn btn-brass" type="button">🎬 إنتاج ونشر أول عمل حقيقي الآن</button>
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

  <script>
    const $ = (id) => document.getElementById(id);
    const KEY = new URLSearchParams(location.search).get("k") || "__BRIDGE_KEY__";

    const PLATFORM_CONFIG = {
      youtube: {
        title: "YouTube — @aljohani_studio",
        methods: [
          { id: "google", label: "حساب Google", needPass: true, userLabel: "بريد Google / Gmail", placeholder: "name@gmail.com", defaultUser: "" },
        ],
      },
      suno: {
        title: "Suno — @commandingtechnology791",
        reuseGoogle: true,
        methods: [
          { id: "google", label: "بحساب Google", needPass: true, userLabel: "بريد Google / Gmail", placeholder: "name@gmail.com", defaultUser: "" },
          { id: "email", label: "إيميل Suno", needPass: true, userLabel: "البريد الإلكتروني في Suno", placeholder: "email@example.com", defaultUser: "" },
          { id: "phone", label: "رسالة جوال SMS", needPass: false, userLabel: "رقم الجوال (مثال: 05xxxxxxxx)", placeholder: "+9665xxxxxxxx", defaultUser: "" },
        ],
      },
      tiktok: {
        title: "TikTok — @azizalsaleem",
        reuseGoogle: true,
        methods: [
          { id: "password", label: "اسم المستخدم + كلمة سر", needPass: true, userLabel: "اسم المستخدم أو البريد في تيك توك", placeholder: "azizalsaleem", defaultUser: "azizalsaleem" },
          { id: "google", label: "بحساب Google", needPass: true, userLabel: "بريد Google / Gmail", placeholder: "name@gmail.com", defaultUser: "" },
          { id: "phone", label: "رسالة جوال SMS", needPass: false, userLabel: "رقم الجوال المرتبط بتيك توك", placeholder: "+9665xxxxxxxx", defaultUser: "" },
        ],
      },
      instagram: {
        title: "Instagram — @abdulaziz_aljohani1",
        methods: [
          { id: "password", label: "اسم المستخدم + كلمة سر", needPass: true, userLabel: "اسم المستخدم أو البريد أو الهاتف", placeholder: "abdulaziz_aljohani1", defaultUser: "abdulaziz_aljohani1" },
        ],
      },
    };

    let currentPlatform = "youtube";
    let currentMethod = "google";
    let statusData = {};
    let pollTimer = null;
    let snapMeta = { w: 1280, h: 860 };

    $("pages-link").href = `https://abdulazizaljohani.github.io/turath-swarm-os/#bridge=${encodeURIComponent(location.origin)}&k=${encodeURIComponent(KEY)}`;

    function showMsg(kind, text) {
      const box = $("status-msg");
      if (!text) { box.className = "msg-box"; box.textContent = ""; return; }
      box.className = `msg-box ${kind}`;
      box.textContent = text;
    }

    function stopPoll() {
      if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
    }

    function renderAccounts() {
      const accs = (statusData && statusData.accounts) || {};
      const order = ["youtube", "suno", "tiktok", "instagram"];
      $("acc-list").innerHTML = order.map((id) => {
        const a = accs[id] || {};
        const ok = Boolean(a.connected);
        const cls = id === currentPlatform ? "acc-btn active" : "acc-btn";
        return `<button class="${cls}" data-plat="${id}" type="button">
          <div class="acc-meta">
            <strong>${a.label || id}</strong>
            <span>${a.handle || ""}</span>
          </div>
          <span class="${ok ? "badge ok" : "badge"}">${ok ? "✅ متصل" : "⏳ غير مربوط"}</span>
        </button>`;
      }).join("");

      $("acc-list").querySelectorAll(".acc-btn").forEach((b) => {
        b.addEventListener("click", () => selectPlatform(b.dataset.plat));
      });

      const ap = Boolean(statusData && statusData.autopilot_enabled);
      $("toggle-autopilot").setAttribute("aria-checked", String(ap));
      $("autopilot-sw").className = ap ? "switch on" : "switch";
      $("autopilot-lbl").textContent = ap ? "الحالة: مفعل كل ساعة" : "الحالة: متوقف";

      const cfg = PLATFORM_CONFIG[currentPlatform];
      const hasSso = Boolean(statusData && statusData.has_google_sso);
      $("btn-google-reuse").style.display = (cfg.reuseGoogle && hasSso) ? "block" : "none";
    }

    function selectPlatform(plat) {
      stopPoll();
      currentPlatform = plat;
      const cfg = PLATFORM_CONFIG[plat];
      currentMethod = cfg.methods[0].id;
      $("form-title").textContent = cfg.title;
      $("step2-box").style.display = "none";
      $("manual-drawer").open = false;
      showMsg("", "");
      renderFormForMethod();
      renderAccounts();
    }

    function renderFormForMethod() {
      const cfg = PLATFORM_CONFIG[currentPlatform];
      const mCfg = cfg.methods.find((m) => m.id === currentMethod) || cfg.methods[0];
      currentMethod = mCfg.id;

      $("methods-bar").innerHTML = cfg.methods.length > 1
        ? cfg.methods.map((m) => `<button type="button" class="m-pill ${m.id === currentMethod ? "active" : ""}" data-m="${m.id}">${m.label}</button>`).join("")
        : "";
      $("methods-bar").querySelectorAll(".m-pill").forEach((b) => {
        b.addEventListener("click", () => { currentMethod = b.dataset.m; renderFormForMethod(); });
      });

      $("lbl-username").textContent = mCfg.userLabel;
      $("in-username").placeholder = mCfg.placeholder;
      $("in-username").value = mCfg.defaultUser || "";
      $("in-password").value = "";
      $("pass-wrap").style.display = mCfg.needPass ? "flex" : "none";
    }

    async function loadStatus() {
      try {
        const r = await fetch(`/api/status?k=${encodeURIComponent(KEY)}`);
        if (r.ok) {
          statusData = await r.json();
          renderAccounts();
        }
      } catch (_) {}
    }

    async function loadSnapshot() {
      try {
        const r = await fetch(`/api/frame?k=${encodeURIComponent(KEY)}&platform=${encodeURIComponent(currentPlatform)}`);
        if (!r.ok) return;
        const d = await r.json();
        snapMeta = { w: d.w || 1280, h: d.h || 860 };
        $("snap-img").src = "data:image/jpeg;base64," + d.img;
      } catch (_) {}
    }

    function handleLoginResult(res) {
      if (res.status) { statusData = res.status; renderAccounts(); }

      const choicesEl = $("choices-wrap");
      const anotherBtn = $("btn-another-way");
      choicesEl.style.display = "none";
      choicesEl.innerHTML = "";
      anotherBtn.style.display = res.can_try_another_way ? "block" : "none";

      if (res.state === "connected") {
        stopPoll();
        $("step2-box").style.display = "none";
        $("in-password").value = "";
        showMsg("ok", res.message);
        return;
      }

      if (res.state === "need_challenge_choice") {
        stopPoll();
        $("step2-box").style.display = "flex";
        $("step2-title").textContent = res.message || "اختر طريقة التحقق:";
        $("challenge-num").style.display = "none";
        $("otp-form-wrap").style.display = "none";
        anotherBtn.style.display = "none";
        choicesEl.style.display = "flex";
        choicesEl.innerHTML = (res.choices || []).map((c) =>
          `<button type="button" class="btn" data-cidx="${c.index}" style="min-height:50px;font-size:0.94rem;text-align:right;">${c.label}</button>`
        ).join("");
        choicesEl.querySelectorAll("[data-cidx]").forEach((btn) => {
          btn.addEventListener("click", async () => {
            choicesEl.querySelectorAll("button").forEach((x) => { x.disabled = true; });
            showMsg("info", "جاري تفعيل طريقة التحقق المختارة...");
            try {
              const cr = await fetch(`/api/challenge-choice?k=${encodeURIComponent(KEY)}`, {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ platform: currentPlatform, index: Number(btn.dataset.cidx) }),
              });
              const cd = await cr.json();
              if (!cr.ok) showMsg("err", cd.detail || "تعذر اختيار طريقة التحقق");
              else handleLoginResult(cd);
            } catch (_) {
              showMsg("err", "خطأ في الاتصال");
            }
          });
        });
        showMsg("info", res.message);
        return;
      }

      if (res.state === "need_phone_approval") {
        $("step2-box").style.display = "flex";
        $("step2-title").textContent = res.message;
        $("otp-form-wrap").style.display = "none";
        if (res.challenge_number) {
          $("challenge-num").style.display = "block";
          $("challenge-num").textContent = res.challenge_number;
        } else {
          $("challenge-num").style.display = "none";
        }
        showMsg("info", "بانتظار موافقتك على إشعار جوالك...");
        stopPoll();
        pollTimer = setInterval(async () => {
          try {
            const pr = await fetch(`/api/poll-login?k=${encodeURIComponent(KEY)}&platform=${encodeURIComponent(currentPlatform)}`);
            if (!pr.ok) return;
            const pd = await pr.json();
            if (pd.state === "connected") handleLoginResult(pd);
          } catch (_) {}
        }, 1800);
        return;
      }

      if (res.state === "need_otp" || res.state === "need_password") {
        $("step2-box").style.display = "flex";
        $("challenge-num").style.display = "none";
        $("otp-form-wrap").style.display = "flex";
        $("step2-title").textContent = res.message;
        const otpEl = $("in-otp");
        otpEl.value = "";
        const kind = res.state === "need_password" ? "password" : (res.input_kind || "numeric");
        if (kind === "password") {
          otpEl.type = "password";
          otpEl.inputMode = "text";
          otpEl.autocomplete = "current-password";
          otpEl.placeholder = "أدخل كلمة المرور...";
        } else if (kind === "tel") {
          otpEl.type = "tel";
          otpEl.inputMode = "tel";
          otpEl.autocomplete = "tel";
          otpEl.placeholder = "+9665xxxxxxxx";
        } else if (kind === "email") {
          otpEl.type = "email";
          otpEl.inputMode = "email";
          otpEl.autocomplete = "email";
          otpEl.placeholder = "email@example.com";
        } else if (kind === "numeric") {
          otpEl.type = "text";
          otpEl.inputMode = "numeric";
          otpEl.autocomplete = "one-time-code";
          otpEl.placeholder = "أدخل رمز التحقق...";
        } else {
          otpEl.type = "text";
          otpEl.inputMode = "text";
          otpEl.autocomplete = "one-time-code";
          otpEl.placeholder = "أدخل الإجابة المطلوبة...";
        }
        showMsg("info", res.message);
        setTimeout(() => otpEl.focus(), 100);
        return;
      }

      if (res.state === "need_human_check") {
        $("step2-box").style.display = res.can_try_another_way ? "flex" : "none";
        $("challenge-num").style.display = "none";
        $("otp-form-wrap").style.display = "none";
        $("step2-title").textContent = res.can_try_another_way ? "خيارات تحقق أخرى:" : "";
        showMsg("info", res.message);
        $("manual-drawer").open = true;
        loadSnapshot();
        return;
      }

      if (res.can_try_another_way) {
        $("step2-box").style.display = "flex";
        $("challenge-num").style.display = "none";
        $("otp-form-wrap").style.display = "none";
        $("step2-title").textContent = "بدائل التحقق الأمني:";
      } else {
        $("step2-box").style.display = "none";
      }
      showMsg("err", res.message || "حدث خطأ أثناء تسجيل الدخول");
    }

    async function runLogin(methodOverride) {
      stopPoll();
      const btn = $("btn-auto-login");
      const reuseBtn = $("btn-google-reuse");
      btn.disabled = true;
      reuseBtn.disabled = true;
      btn.textContent = "⏳ جاري تسجيل الدخول تلقائياً...";
      showMsg("info", "جاري تسجيل الدخول على السحابة...");
      try {
        const r = await fetch(`/api/login?k=${encodeURIComponent(KEY)}`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            platform: currentPlatform,
            method: methodOverride || currentMethod,
            identifier: $("in-username").value.trim(),
            password: $("in-password").value,
          }),
        });
        const d = await r.json();
        if (!r.ok) showMsg("err", d.detail || "تعذر تنفيذ تسجيل الدخول");
        else handleLoginResult(d);
      } catch (_) {
        showMsg("err", "انقطع الاتصال — أعد المحاولة.");
      } finally {
        btn.disabled = false;
        reuseBtn.disabled = false;
        btn.textContent = "🚀 دخول تلقائي وتشفير الجلسة في GitHub";
      }
    }

    $("native-login-form").addEventListener("submit", (e) => {
      e.preventDefault();
      runLogin(null);
    });

    $("btn-google-reuse").addEventListener("click", () => runLogin("google_reuse"));

    $("btn-eye").addEventListener("click", () => {
      const p = $("in-password");
      const show = p.type === "password";
      p.type = show ? "text" : "password";
      $("btn-eye").textContent = show ? "🙈" : "👁️";
    });

    async function submitOtpStep() {
      const btn = $("btn-verify-step");
      btn.disabled = true;
      btn.textContent = "⏳ جاري التحقق...";
      try {
        const r = await fetch(`/api/verify-step?k=${encodeURIComponent(KEY)}`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ platform: currentPlatform, code: $("in-otp").value.trim() }),
        });
        const d = await r.json();
        if (!r.ok) showMsg("err", d.detail || "فشل التحقق من الرمز");
        else handleLoginResult(d);
      } catch (_) {
        showMsg("err", "خطأ في الاتصال");
      } finally {
        btn.disabled = false;
        btn.textContent = "✅ تأكيد الرمز وحفظ الجلسة";
      }
    }

    $("btn-verify-step").addEventListener("click", submitOtpStep);
    $("in-otp").addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        submitOtpStep();
      }
    });

    $("btn-another-way").addEventListener("click", async () => {
      const btn = $("btn-another-way");
      btn.disabled = true;
      showMsg("info", "جاري جلب خيارات التحقق البديلة (SMS / الهاتف / البريد)...");
      try {
        const r = await fetch(`/api/try-another-way?k=${encodeURIComponent(KEY)}`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ platform: currentPlatform }),
        });
        const d = await r.json();
        if (!r.ok) showMsg("err", d.detail || "تعذر عرض خيارات أخرى");
        else handleLoginResult(d);
      } catch (_) {
        showMsg("err", "خطأ في الاتصال");
      } finally {
        btn.disabled = false;
      }
    });

    $("manual-drawer").addEventListener("toggle", () => {
      if ($("manual-drawer").open) loadSnapshot();
    });

    $("snap-img").addEventListener("click", async (ev) => {
      $("snap-text").focus();
      const rect = ev.target.getBoundingClientRect();
      const x = Math.round(((ev.clientX - rect.left) / rect.width) * snapMeta.w);
      const y = Math.round(((ev.clientY - rect.top) / rect.height) * snapMeta.h);
      await fetch(`/api/action?k=${encodeURIComponent(KEY)}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ type: "click", x, y }),
      });
      setTimeout(loadSnapshot, 650);
    });

    async function sendSnapText() {
      const box = $("snap-text");
      const val = box.value;
      box.value = "";
      await fetch(`/api/action?k=${encodeURIComponent(KEY)}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(val ? { type: "insert_text", text: val, submit: true } : { type: "key", key: "Enter" }),
      });
      setTimeout(loadSnapshot, 750);
    }

    $("btn-snap-send").addEventListener("click", sendSnapText);
    $("snap-text").addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        sendSnapText();
      }
    });
    $("btn-snap-refresh").addEventListener("click", loadSnapshot);
    $("btn-snap-scroll").addEventListener("click", async () => {
      await fetch(`/api/action?k=${encodeURIComponent(KEY)}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ type: "scroll", dy: 280 }),
      });
      setTimeout(loadSnapshot, 450);
    });
    $("btn-snap-tab").addEventListener("click", async () => {
      await fetch(`/api/action?k=${encodeURIComponent(KEY)}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ type: "key", key: "Tab" }),
      });
      setTimeout(loadSnapshot, 400);
    });
    $("btn-snap-del").addEventListener("click", async () => {
      await fetch(`/api/action?k=${encodeURIComponent(KEY)}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ type: "key", key: "Backspace" }),
      });
      setTimeout(loadSnapshot, 400);
    });

    $("btn-force-save").addEventListener("click", async () => {
      try {
        const r = await fetch(`/api/save-session?k=${encodeURIComponent(KEY)}`, { method: "POST" });
        const d = await r.json();
        if (!r.ok) showMsg("err", d.detail || "لم تكتمل الجلسة بعد");
        else handleLoginResult(d);
      } catch (_) { showMsg("err", "خطأ في الاتصال"); }
    });

    $("btn-produce-now").addEventListener("click", async () => {
      const btn = $("btn-produce-now");
      btn.disabled = true;
      btn.textContent = "⏳ جاري الإطلاق...";
      try {
        const r = await fetch(`/api/trigger-now?k=${encodeURIComponent(KEY)}`, { method: "POST" });
        const d = await r.json();
        showMsg(r.ok ? "ok" : "err", r.ok ? "🎬 تم إطلاق الإنتاج! سيصلك الفيديو على تليجرام عند اكتماله." : (d.detail || "تعذر الإطلاق"));
      } catch (_) {
        showMsg("err", "خطأ في الاتصال");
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
          body: JSON.stringify({ enabled: !(statusData && statusData.autopilot_enabled) }),
        });
        if (r.ok) {
          statusData = await r.json();
          renderAccounts();
        }
      } catch (_) {}
    });

    selectPlatform("youtube");
    loadStatus();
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
    return HTMLResponse(content=BRIDGE_HTML.replace("__BRIDGE_KEY__", BRIDGE_KEY))


@app.get("/api/health")
async def bridge_health() -> Dict[str, Any]:
    return {"ok": True, "service": "turath-native-login-bridge"}


@app.get("/api/status")
async def api_status(request: Request) -> Dict[str, Any]:
    _check_auth(request)
    return await sync_status_from_github_secrets()


@app.post("/api/login")
async def api_login(req: LoginReq, request: Request) -> Dict[str, Any]:
    _check_auth(request)
    return await auto_login.start_login(req.platform, req.method, req.identifier, req.password)


@app.post("/api/verify-step")
async def api_verify_step(req: VerifyReq, request: Request) -> Dict[str, Any]:
    _check_auth(request)
    return await auto_login.submit_verification_step(req.platform, req.code)


@app.post("/api/challenge-choice")
async def api_challenge_choice(req: ChallengeChoiceReq, request: Request) -> Dict[str, Any]:
    _check_auth(request)
    return await auto_login.choose_challenge_option(req.platform, req.index)


@app.post("/api/try-another-way")
async def api_try_another_way(req: TryAnotherWayReq, request: Request) -> Dict[str, Any]:
    _check_auth(request)
    return await auto_login.try_another_way(req.platform)


@app.get("/api/poll-login")
async def api_poll_login(request: Request, platform: str) -> Dict[str, Any]:
    _check_auth(request)
    return await auto_login.poll_login_state(platform)


@app.get("/api/frame")
async def api_frame(request: Request, platform: Optional[str] = None) -> Dict[str, Any]:
    _check_auth(request)
    return await auto_login.capture_snapshot_on_demand(platform)


@app.post("/api/action")
async def api_action(request: Request) -> Dict[str, Any]:
    _check_auth(request)
    payload = await request.json()
    await auto_login.perform_manual_action(payload)
    return {"ok": True}


@app.post("/api/save-session")
async def api_save_session(request: Request) -> Dict[str, Any]:
    _check_auth(request)
    try:
        return await auto_login.force_save_session()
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
