"""
Free Full-Motion Video Pool (video_swarm/free_video_pool.py) — $0 extra cost
Parallel Playwright Stealth automation with SelfHealer across:
  1. Google Flow (Veo 3.1 / Omni Flash) 9:16 portrait
  2. Qwen Chat (chat.qwen.ai — Wan 3.0)
  3. ImagineArt (watermark-free export)
  4. Meta AI (Vibes)
"""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx

from core.browser_manager import apply_stealth, browser_manager, human_pause
from core.config import settings
from core.self_healer import self_healer
from database.queue_db import db

logger = logging.getLogger("turath.free_video_pool")


class FreeVideoPool:
    """Orchestrates zero-cost browser-based full-motion video generation across daily quotas."""

    def _logged_in_account(self, platform: str) -> Optional[Dict[str, Any]]:
        accs = db.list_accounts(role="generator", platform=platform)
        active = [a for a in accs if a["enabled"] and a["is_logged_in"]]
        return active[0] if active else None

    async def generate_clip(
        self,
        prompt: str,
        output_mp4: Path,
        duration_sec: float = 5.0,
        job_id: Optional[str] = None,
    ) -> Optional[Path]:
        priority = list(
            settings.get(
                "production",
                "free_video_pool_priority",
                default=["google_flow", "qwen_wan3", "imagine_art", "meta_vibes"],
            )
        )
        for provider in priority:
            res: Optional[Path] = None
            if provider == "google_flow":
                res = await self._gen_google_flow(prompt, output_mp4, job_id)
            elif provider == "qwen_wan3":
                res = await self._gen_qwen_wan3(prompt, output_mp4, job_id)
            elif provider == "imagine_art":
                res = await self._gen_imagine_art(prompt, output_mp4, job_id)
            elif provider == "meta_vibes":
                res = await self._gen_meta_vibes(prompt, output_mp4, job_id)
            if res and res.exists() and res.stat().st_size > 25_000:
                return res
        return None

    async def _download_video(self, video_url: str, output_mp4: Path) -> Optional[Path]:
        async with httpx.AsyncClient(timeout=90.0, follow_redirects=True) as client:
            resp = await client.get(video_url)
            resp.raise_for_status()
            output_mp4.parent.mkdir(parents=True, exist_ok=True)
            output_mp4.write_bytes(resp.content)
        return output_mp4

    async def _gen_google_flow(self, prompt: str, output_mp4: Path, job_id: Optional[str]) -> Optional[Path]:
        acc = self._logged_in_account("google_ultra")
        if not acc:
            return None
        try:
            async with browser_manager.open_context(acc["profile_dir"], headless=True, proxy_url=acc.get("proxy_url")) as ctx:
                page = await ctx.new_page()
                await apply_stealth(page)
                await page.goto("https://labs.google/fx/tools/flow", wait_until="domcontentloaded", timeout=45000)
                await human_pause(1.5, 3.0)
                await self_healer.locate_and_act(page, "google_flow", "new_project_btn", action="click", timeout_ms=5000)
                await self_healer.locate_and_act(page, "google_flow", "aspect_9_16_btn", action="click", timeout_ms=5000)
                await self_healer.locate_and_act(page, "google_flow", "model_select", action="click", timeout_ms=4000)
                ok = await self_healer.locate_and_act(
                    page, "google_flow", "prompt_textarea", action="fill", value=f"9:16 vertical cinematic comedy, no text, no watermark: {prompt}"
                )
                if not ok:
                    return None
                await self_healer.locate_and_act(page, "google_flow", "generate_btn", action="click")

                for _ in range(36):
                    await asyncio.sleep(3.0)
                    src = await page.evaluate(
                        "() => { const v = document.querySelector('video[src], video source[src]'); return v ? (v.src || v.getAttribute('src')) : ''; }"
                    )
                    if src and src.startswith("http"):
                        saved = await self._download_video(src, output_mp4)
                        db.record_cost("google_flow_veo31", 0.0, "Google Flow 9:16 video clip", job_id)
                        return saved
        except Exception as exc:
            logger.warning("Google Flow generation failed: %s", exc)
        return None

    async def _gen_qwen_wan3(self, prompt: str, output_mp4: Path, job_id: Optional[str]) -> Optional[Path]:
        acc = self._logged_in_account("qwen")
        if not acc:
            return None
        try:
            async with browser_manager.open_context(acc["profile_dir"], headless=True, proxy_url=acc.get("proxy_url")) as ctx:
                page = await ctx.new_page()
                await apply_stealth(page)
                await page.goto("https://chat.qwen.ai", wait_until="domcontentloaded", timeout=45000)
                await human_pause(1.5, 2.8)
                await self_healer.locate_and_act(page, "qwen_chat", "video_mode_btn", action="click", timeout_ms=5000)
                ok = await self_healer.locate_and_act(
                    page, "qwen_chat", "prompt_input", action="fill", value=f"Generate 9:16 vertical comedy video, clean no text: {prompt}"
                )
                if not ok:
                    return None
                await self_healer.locate_and_act(page, "qwen_chat", "send_btn", action="click")

                for _ in range(40):
                    await asyncio.sleep(3.0)
                    src = await page.evaluate(
                        "() => { const v = document.querySelector('video[src]'); return v ? v.src : ''; }"
                    )
                    if src and src.startswith("http"):
                        saved = await self._download_video(src, output_mp4)
                        db.record_cost("qwen_wan3", 0.0, "Qwen Chat Wan 3.0 free clip", job_id)
                        return saved
        except Exception as exc:
            logger.warning("Qwen Wan 3.0 generation failed: %s", exc)
        return None

    async def _gen_imagine_art(self, prompt: str, output_mp4: Path, job_id: Optional[str]) -> Optional[Path]:
        acc = self._logged_in_account("imagine_art")
        if not acc:
            return None
        try:
            async with browser_manager.open_context(acc["profile_dir"], headless=True, proxy_url=acc.get("proxy_url")) as ctx:
                page = await ctx.new_page()
                await apply_stealth(page)
                await page.goto("https://www.imagine.art/dashboard/video", wait_until="domcontentloaded", timeout=45000)
                await self_healer.locate_and_act(page, "imagine_art", "ratio_9_16", action="click", timeout_ms=4000)
                ok = await self_healer.locate_and_act(page, "imagine_art", "prompt_input", action="fill", value=prompt)
                if not ok:
                    return None
                await self_healer.locate_and_act(page, "imagine_art", "generate_btn", action="click")
                for _ in range(36):
                    await asyncio.sleep(3.0)
                    src = await page.evaluate(
                        "() => { const v = document.querySelector('video[src]'); return v ? v.src : ''; }"
                    )
                    if src and src.startswith("http"):
                        saved = await self._download_video(src, output_mp4)
                        db.record_cost("imagine_art", 0.0, "ImagineArt watermark-free clip", job_id)
                        return saved
        except Exception as exc:
            logger.warning("ImagineArt generation failed: %s", exc)
        return None

    async def _gen_meta_vibes(self, prompt: str, output_mp4: Path, job_id: Optional[str]) -> Optional[Path]:
        acc = self._logged_in_account("meta_vibes")
        if not acc:
            return None
        try:
            async with browser_manager.open_context(acc["profile_dir"], headless=True, proxy_url=acc.get("proxy_url")) as ctx:
                page = await ctx.new_page()
                await apply_stealth(page)
                await page.goto("https://www.meta.ai", wait_until="domcontentloaded", timeout=45000)
                ok = await self_healer.locate_and_act(
                    page, "meta_vibes", "prompt_input", action="fill", value=f"Animate a 9:16 portrait video: {prompt}"
                )
                if not ok:
                    return None
                await self_healer.locate_and_act(page, "meta_vibes", "send_btn", action="click")
                for _ in range(30):
                    await asyncio.sleep(3.0)
                    src = await page.evaluate(
                        "() => { const v = document.querySelector('video[src]'); return v ? v.src : ''; }"
                    )
                    if src and src.startswith("http"):
                        saved = await self._download_video(src, output_mp4)
                        db.record_cost("meta_vibes", 0.0, "Meta AI Vibes free clip", job_id)
                        return saved
        except Exception as exc:
            logger.warning("Meta AI Vibes generation failed: %s", exc)
        return None


free_video_pool = FreeVideoPool()
