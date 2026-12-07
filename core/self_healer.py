"""Self-healing UI selector engine powered by Gemini Vision + Process Watchdog & Disk Cleaner."""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import shutil
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Coroutine, Dict, List, Optional, Tuple

import httpx

from core.config import SELECTORS_PATH, TEMP_DIR, settings
from database.queue_db import db

logger = logging.getLogger("turath.self_healer")


class SelectorRegistry:
    """Thread-safe selector store backed by config/selectors.json."""

    def __init__(self, path: Path = SELECTORS_PATH) -> None:
        self.path = path
        self._lock = threading.RLock()
        self._data: Dict[str, Any] = self._load()

    def _load(self) -> Dict[str, Any]:
        if not self.path.exists():
            return {"_meta": {"schema_version": 1, "self_healed_count": 0}}
        with self.path.open("r", encoding="utf-8") as fh:
            return json.load(fh)

    def get_selectors(self, platform: str, element_key: str) -> List[str]:
        with self._lock:
            entry = self._data.get(platform, {}).get(element_key, [])
            if isinstance(entry, str):
                return [entry]
            return list(entry)

    def get_url(self, platform: str) -> str:
        with self._lock:
            return str(self._data.get(platform, {}).get("url", ""))

    def promote_selector(self, platform: str, element_key: str, new_selector: str) -> None:
        """Atomically prepend a healed selector to config/selectors.json."""
        with self._lock:
            plat = self._data.setdefault(platform, {})
            existing = plat.get(element_key, [])
            if isinstance(existing, str):
                existing = [existing]
            cleaned = [s for s in existing if s != new_selector]
            plat[element_key] = [new_selector] + cleaned[:5]
            meta = self._data.setdefault("_meta", {})
            meta["self_healed_count"] = int(meta.get("self_healed_count", 0)) + 1
            meta["last_updated"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            tmp = self.path.with_suffix(".json.tmp")
            with tmp.open("w", encoding="utf-8") as fh:
                json.dump(self._data, fh, ensure_ascii=False, indent=2)
            tmp.replace(self.path)

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            return json.loads(json.dumps(self._data))


class SelfHealer:
    """
    Automatic Playwright UI recovery via Gemini Vision:
    1. Tries all known selectors for (platform, element_key).
    2. On failure, captures a viewport screenshot + compact DOM interactive map.
    3. Asks Gemini Vision for the new CSS/Playwright selector or normalized click (x, y).
    4. Persists the healed selector into config/selectors.json and executes the action.
    """

    def __init__(self, registry: Optional[SelectorRegistry] = None) -> None:
        self.registry = registry or SelectorRegistry()

    async def locate_and_act(
        self,
        page: Any,
        platform: str,
        element_key: str,
        action: str = "click",
        value: Optional[str] = None,
        goal_hint: str = "",
        timeout_ms: int = 8000,
    ) -> bool:
        selectors = self.registry.get_selectors(platform, element_key)
        for sel in selectors:
            try:
                loc = page.locator(sel).first
                await loc.wait_for(state="visible", timeout=timeout_ms)
                await self._perform(page, loc, action, value)
                return True
            except Exception:
                continue

        logger.warning(
            "All selectors failed for %s.%s — engaging Gemini Vision Self-Healer...",
            platform,
            element_key,
        )
        db.log_event(
            "WARN",
            "self_healer",
            f"Selector failure on {platform}.{element_key}; triggering Gemini Vision repair",
            {"platform": platform, "element": element_key},
        )

        healed = await self._heal_with_gemini_vision(page, platform, element_key, goal_hint or element_key)
        if not healed:
            return False

        new_selector = healed.get("selector")
        if new_selector:
            try:
                loc = page.locator(new_selector).first
                await loc.wait_for(state="visible", timeout=timeout_ms)
                await self._perform(page, loc, action, value)
                self.registry.promote_selector(platform, element_key, new_selector)
                db.log_event(
                    "INFO",
                    "self_healer",
                    f"Self-healed selector {platform}.{element_key} -> {new_selector}",
                )
                return True
            except Exception as exc:
                logger.warning("Healed selector %s failed execution: %s", new_selector, exc)

        coords = healed.get("click_xy")
        if isinstance(coords, list) and len(coords) == 2:
            try:
                vp = page.viewport_size or {"width": 1280, "height": 800}
                x = float(coords[0]) * vp["width"] if float(coords[0]) <= 1.0 else float(coords[0])
                y = float(coords[1]) * vp["height"] if float(coords[1]) <= 1.0 else float(coords[1])
                await page.mouse.click(x, y)
                if action == "fill" and value is not None:
                    await page.keyboard.type(value, delay=35)
                db.log_event(
                    "INFO",
                    "self_healer",
                    f"Self-healed via Vision coordinates ({int(x)}, {int(y)}) on {platform}.{element_key}",
                )
                return True
            except Exception as exc:
                logger.error("Vision coordinate click failed: %s", exc)
        return False

    async def _perform(self, page: Any, loc: Any, action: str, value: Optional[str]) -> None:
        if action == "click":
            await loc.click()
        elif action == "fill":
            await loc.click()
            await loc.fill(value or "")
        elif action == "type":
            await loc.click()
            await page.keyboard.type(value or "", delay=30)
        elif action == "set_input_files":
            await loc.set_input_files(value)
        elif action == "wait":
            return

    async def _heal_with_gemini_vision(
        self, page: Any, platform: str, element_key: str, goal_hint: str
    ) -> Optional[Dict[str, Any]]:
        api_key = settings.next_gemini_key()
        if not api_key:
            logger.warning("No GEMINI_API_KEYS available for Vision self-healing.")
            return None

        try:
            png_bytes = await page.screenshot(type="png", full_page=False)
            dom_summary = await page.evaluate(
                """() => {
                    const els = Array.from(document.querySelectorAll('button, input, textarea, a, [role="button"], [contenteditable="true"]'));
                    return els.slice(0, 80).map(e => ({
                        tag: e.tagName.toLowerCase(),
                        id: e.id || '',
                        text: (e.innerText || e.getAttribute('aria-label') || e.getAttribute('placeholder') || '').trim().slice(0, 60),
                        testid: e.getAttribute('data-testid') || e.getAttribute('data-e2e') || '',
                        type: e.getAttribute('type') || ''
                    }));
                }"""
            )
        except Exception as exc:
            logger.error("Failed capturing screenshot/DOM for SelfHealer: %s", exc)
            return None

        vision_model = settings.get("gemini", "vision_model", default="gemini-2.5-flash")
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{vision_model}:generateContent?key={api_key}"
        prompt = (
            f"You are a Playwright UI self-healing agent for {platform}.\n"
            f"Target UI element key: '{element_key}' (intent: '{goal_hint}').\n"
            f"Interactive DOM candidates: {json.dumps(dom_summary, ensure_ascii=False)}\n"
            "Look at the screenshot and DOM candidates. Return STRICT JSON only:\n"
            '{"selector": "<valid Playwright CSS or :has-text selector>", "click_xy": [x_norm_0_to_1, y_norm_0_to_1], "confidence": 0.9}'
        )
        payload = {
            "contents": [
                {
                    "parts": [
                        {"text": prompt},
                        {
                            "inline_data": {
                                "mime_type": "image/png",
                                "data": base64.b64encode(png_bytes).decode("ascii"),
                            }
                        },
                    ]
                }
            ],
            "generationConfig": {"temperature": 0.1, "responseMimeType": "application/json"},
        }
        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                resp = await client.post(url, json=payload)
                resp.raise_for_status()
                body = resp.json()
            text = body["candidates"][0]["content"]["parts"][0]["text"]
            return json.loads(text)
        except Exception as exc:
            logger.error("Gemini Vision self-heal request failed: %s", exc)
            return None


class WatchdogAndCleaner:
    """Monitors frozen workers, reclaims stale WAL jobs, and cleans bulky temp files after publish."""

    def __init__(self, restart_callback: Optional[Callable[[str], Coroutine[Any, Any, None]]] = None) -> None:
        self.restart_callback = restart_callback
        self._stop_event = asyncio.Event()

    def stop(self) -> None:
        self._stop_event.set()

    async def run_loop(self) -> None:
        logger.info("Watchdog & Disk Cleaner daemon started.")
        while not self._stop_event.is_set():
            try:
                await self.run_once()
            except Exception as exc:
                logger.error("Watchdog cycle error: %s", exc)
            interval = int(settings.get("system", "watchdog_interval_sec", default=30))
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=interval)
            except asyncio.TimeoutError:
                pass

    async def run_once(self) -> Dict[str, int]:
        stale_sec = int(settings.get("system", "worker_stale_timeout_sec", default=300))
        reclaimed = db.reclaim_stale_jobs(stale_seconds=stale_sec)
        restarted_workers = 0

        now_ts = time.time()
        for w in db.list_workers():
            if w["status"] == "stopped":
                continue
            try:
                hb_dt = datetime.strptime(w["last_heartbeat"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
                age = now_ts - hb_dt.timestamp()
                if age > stale_sec:
                    logger.warning("Worker %s frozen for %.0fs — triggering restart", w["worker_id"], age)
                    db.upsert_heartbeat(w["worker_id"], w["role"], "restarting", last_error="Watchdog stall recovery")
                    if self.restart_callback:
                        await self.restart_callback(w["worker_id"])
                    restarted_workers += 1
            except Exception:
                continue

        cleaned_files = 0
        if settings.get("system", "cleanup_temp_after_publish", default=True):
            cleaned_files = self.cleanup_temp_files()

        if reclaimed or restarted_workers or cleaned_files:
            db.log_event(
                "INFO",
                "watchdog",
                f"Watchdog cycle: reclaimed={reclaimed}, restarted={restarted_workers}, cleaned_temp={cleaned_files}",
            )
        return {
            "reclaimed_jobs": reclaimed,
            "restarted_workers": restarted_workers,
            "cleaned_files": cleaned_files,
        }

    def cleanup_temp_files(self) -> int:
        retention_hours = float(settings.get("system", "temp_retention_hours", default=12))
        cutoff = time.time() - retention_hours * 3600.0
        removed = 0
        if not TEMP_DIR.exists():
            return 0
        for item in TEMP_DIR.iterdir():
            try:
                if item.stat().st_mtime < cutoff:
                    if item.is_dir():
                        shutil.rmtree(item, ignore_errors=True)
                    else:
                        item.unlink(missing_ok=True)
                    removed += 1
            except Exception:
                continue
        return removed


selector_registry = SelectorRegistry()
self_healer = SelfHealer(selector_registry)
