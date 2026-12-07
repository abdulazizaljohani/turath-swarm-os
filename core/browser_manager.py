"""Playwright Stealth Persistent Profiles manager with per-account isolation, proxies, and human behavior."""
from __future__ import annotations

import asyncio
import logging
import random
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator, Dict, Optional

from core.config import PROFILES_DIR

logger = logging.getLogger("turath.browser")

PLATFORM_LOGIN_URLS: Dict[str, str] = {
    "suno_v6": "https://suno.com/create",
    "google_ultra": "https://labs.google/fx/tools/flow",
    "gemini_web": "https://gemini.google.com/app",
    "qwen": "https://chat.qwen.ai",
    "imagine_art": "https://www.imagine.art/dashboard/video",
    "meta_vibes": "https://www.meta.ai",
    "tiktok": "https://www.tiktok.com/login",
    "youtube_shorts": "https://studio.youtube.com",
    "instagram_reels": "https://www.instagram.com/accounts/login/",
}

STEALTH_INIT_SCRIPT = """
Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
Object.defineProperty(navigator, 'languages', { get: () => ['ar-SA', 'ar', 'en-US', 'en'] });
window.chrome = window.chrome || { runtime: {} };
"""


async def apply_stealth(page: Any) -> None:
    """Apply playwright-stealth (supports both v1 stealth_async and v2 Stealth().apply_stealth_async)."""
    await page.add_init_script(STEALTH_INIT_SCRIPT)
    try:
        import playwright_stealth  # type: ignore

        if hasattr(playwright_stealth, "stealth_async"):
            await playwright_stealth.stealth_async(page)
        elif hasattr(playwright_stealth, "Stealth"):
            await playwright_stealth.Stealth().apply_stealth_async(page)
    except Exception as exc:
        logger.debug("Fallback built-in stealth script active (%s)", exc)


async def human_pause(min_sec: float = 0.8, max_sec: float = 2.6) -> None:
    await asyncio.sleep(random.uniform(min_sec, max_sec))


async def human_type(page: Any, text: str) -> None:
    for ch in text:
        await page.keyboard.type(ch)
        await asyncio.sleep(random.uniform(0.025, 0.085))


class PersistentBrowserManager:
    """Manages isolated Chrome/Chromium persistent profiles per generator or social publisher account."""

    def __init__(self, profiles_root: Path = PROFILES_DIR) -> None:
        self.profiles_root = Path(profiles_root)
        self.profiles_root.mkdir(parents=True, exist_ok=True)
        self._profile_locks: Dict[str, asyncio.Lock] = {}

    def _lock_for(self, profile_key: str) -> asyncio.Lock:
        if profile_key not in self._profile_locks:
            self._profile_locks[profile_key] = asyncio.Lock()
        return self._profile_locks[profile_key]

    def profile_path(self, profile_name: str) -> Path:
        safe = "".join(c if c.isalnum() or c in ("_", "-") else "_" for c in profile_name)
        p = self.profiles_root / safe
        p.mkdir(parents=True, exist_ok=True)
        return p

    @asynccontextmanager
    async def open_context(
        self,
        profile_dir: Path | str,
        headless: bool = True,
        proxy_url: Optional[str] = None,
        locale: str = "ar-SA",
    ) -> AsyncIterator[Any]:
        from playwright.async_api import async_playwright

        pdir = Path(profile_dir)
        pdir.mkdir(parents=True, exist_ok=True)
        lock = self._lock_for(str(pdir.resolve()))

        async with lock:
            async with async_playwright() as pw:
                launch_kwargs: Dict[str, Any] = {
                    "user_data_dir": str(pdir),
                    "headless": headless,
                    "viewport": {"width": 1366, "height": 860},
                    "locale": locale,
                    "timezone_id": "Asia/Riyadh",
                    "accept_downloads": True,
                    "args": [
                        "--disable-blink-features=AutomationControlled",
                        "--no-sandbox",
                        "--disable-dev-shm-usage",
                        "--lang=ar-SA,ar,en-US",
                    ],
                }
                if proxy_url:
                    launch_kwargs["proxy"] = {"server": proxy_url}

                context = await pw.chromium.launch_persistent_context(**launch_kwargs)
                try:
                    yield context
                finally:
                    await context.close()

    async def launch_interactive_login(
        self,
        account_id: str,
        platform: str,
        profile_dir: Path | str,
        proxy_url: Optional[str] = None,
        timeout_sec: int = 300,
    ) -> bool:
        """
        Opens a visible Chrome window on the user's desktop with the persistent profile
        so the user logs in ONCE and cookies/storage are permanently saved.
        """
        url = PLATFORM_LOGIN_URLS.get(platform, "https://google.com")
        logger.info("Launching one-time interactive login for %s (%s) -> %s", account_id, platform, url)
        try:
            async with self.open_context(profile_dir, headless=False, proxy_url=proxy_url) as ctx:
                page = ctx.pages[0] if ctx.pages else await ctx.new_page()
                await apply_stealth(page)
                await page.goto(url, wait_until="domcontentloaded", timeout=45000)
                # Wait until user closes the browser window or timeout expires
                start = asyncio.get_event_loop().time()
                while not page.is_closed() and (asyncio.get_event_loop().time() - start) < timeout_sec:
                    await asyncio.sleep(1.0)
            return True
        except Exception as exc:
            logger.error("Interactive login launch failed (headless environment?): %s", exc)
            return False


browser_manager = PersistentBrowserManager()
