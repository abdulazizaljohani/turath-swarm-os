"""
Suno v6 Parallel Pool (audio_swarm/suno_v6_pool.py)
Automates multiple persistent Playwright profiles/tabs concurrently for Suno Cover v6:
uploads 46s heritage seed clip -> selects Cover v6 -> injects Gemini Full-Tashkeel lyrics
with [Immediate Vocal Entry] [Zero Intro] -> full vocal transformation -> downloads audio.
"""
from __future__ import annotations

import asyncio
import itertools
import logging
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx

from core.browser_manager import apply_stealth, browser_manager, human_pause
from core.config import TEMP_DIR, settings
from core.self_healer import self_healer
from database.models import ScriptPackage
from database.queue_db import db

logger = logging.getLogger("turath.suno_v6")


class SunoV6ParallelPool:
    """Multi-account, multi-tab parallel Suno v6 Cover engine."""

    def __init__(self) -> None:
        self._rr_idx = 0
        self._tab_sem = asyncio.Semaphore(max(1, int(settings.get("production", "suno_parallel_tabs", default=3))))

    def available_accounts(self) -> List[Dict[str, Any]]:
        accs = db.list_accounts(role="generator", platform="suno_v6")
        return [a for a in accs if a["enabled"] and a["is_logged_in"]]

    def _next_account(self) -> Optional[Dict[str, Any]]:
        accs = self.available_accounts()
        if not accs:
            return None
        acc = accs[self._rr_idx % len(accs)]
        self._rr_idx += 1
        return acc

    async def generate_cover(
        self,
        reference_audio: Path,
        script: ScriptPackage,
        output_path: Path,
        job_id: Optional[str] = None,
    ) -> Optional[Path]:
        acc = self._next_account()
        if not acc:
            logger.info("No logged-in Suno v6 account profile available; router will fall back to fast engines.")
            return None

        async with self._tab_sem:
            try:
                return await self._run_cover_flow(acc, reference_audio, script, output_path, job_id)
            except Exception as exc:
                logger.error("Suno v6 cover failed on account %s: %s", acc["name"], exc)
                db.log_event("WARN", "suno_v6", f"Suno v6 cover failed on {acc['name']}: {exc}")
                return None

    async def _run_cover_flow(
        self,
        account: Dict[str, Any],
        reference_audio: Path,
        script: ScriptPackage,
        output_path: Path,
        job_id: Optional[str],
    ) -> Optional[Path]:
        async with browser_manager.open_context(
            account["profile_dir"],
            headless=True,
            proxy_url=account.get("proxy_url"),
        ) as ctx:
            page = await ctx.new_page()
            await apply_stealth(page)
            await page.goto("https://suno.com/create", wait_until="domcontentloaded", timeout=45000)
            await human_pause(1.8, 3.2)

            # 1. Enable Custom Mode
            await self_healer.locate_and_act(
                page, "suno_v6", "custom_mode_toggle", action="click", goal_hint="Toggle Suno Custom lyrics mode"
            )
            await human_pause(0.6, 1.4)

            # 2. Upload 46s Heritage Audio Reference & select Cover v6
            await self_healer.locate_and_act(
                page, "suno_v6", "upload_audio_btn", action="click", goal_hint="Upload reference audio button"
            )
            await human_pause(0.8, 1.5)

            file_input = page.locator("input[type='file']").first
            await file_input.set_input_files(str(reference_audio))
            await asyncio.sleep(5.0)

            await self_healer.locate_and_act(
                page, "suno_v6", "cover_mode_btn", action="click", goal_hint="Select Cover mode on uploaded audio"
            )
            await human_pause(0.8, 1.5)

            # Select v6 model if dropdown visible
            await self_healer.locate_and_act(
                page, "suno_v6", "version_selector", action="click", goal_hint="Select Suno v6 version", timeout_ms=4000
            )

            # 3. Fill exact 7-Dialect Suno Phonetic lyrics starting with [start with singer, no music intro]
            suno_lyrics_payload = script.suno_lyrics_phonetic or script.lyrics_full_tashkeel
            lyrics_ok = await self_healer.locate_and_act(
                page,
                "suno_v6",
                "lyrics_textarea",
                action="fill",
                value=suno_lyrics_payload,
                goal_hint="Fill Suno custom lyrics textarea",
            )
            if not lyrics_ok:
                raise RuntimeError("Could not locate Suno lyrics textarea even after SelfHealer.")

            style_prompt = (
                f"{script.suno_style_prompt}, complete new voice, crystal-clear Arabian vocals, "
                "immediate vocal entry, zero instrumental intro, no silence"
            )
            await self_healer.locate_and_act(
                page, "suno_v6", "style_textarea", action="fill", value=style_prompt, goal_hint="Fill Suno music style"
            )
            await self_healer.locate_and_act(
                page, "suno_v6", "title_input", action="fill", value=f"Turath_{script.seed_id[-6:]}", timeout_ms=4000
            )

            # Intercept generated audio CDN URLs while clicking Create
            captured_audio_urls: List[str] = []

            def _on_response(resp: Any) -> None:
                u = resp.url
                if any(ext in u for ext in (".mp3", ".wav", "cdn1.suno.ai", "cdn2.suno.ai")) and resp.status == 200:
                    captured_audio_urls.append(u)

            page.on("response", _on_response)

            # 4. Trigger Create
            create_ok = await self_healer.locate_and_act(
                page, "suno_v6", "create_btn", action="click", goal_hint="Click Suno Create song button"
            )
            if not create_ok:
                raise RuntimeError("Could not click Suno Create button.")

            # 5. Wait up to 120s for audio stream/download URL
            for _ in range(40):
                await asyncio.sleep(3.0)
                if captured_audio_urls:
                    break
                # Also check DOM <audio src="...">
                dom_src = await page.evaluate(
                    "() => { const a = document.querySelector('audio[src]'); return a ? a.src : ''; }"
                )
                if dom_src and dom_src.startswith("http"):
                    captured_audio_urls.append(dom_src)
                    break

            if not captured_audio_urls:
                # Fallback UI download menu click
                async with page.expect_download(timeout=30000) as dl_info:
                    await self_healer.locate_and_act(page, "suno_v6", "download_menu", action="click")
                    await self_healer.locate_and_act(page, "suno_v6", "download_audio_item", action="click")
                download = await dl_info.value
                raw_dl = TEMP_DIR / f"suno_{uuid.uuid4().hex[:8]}.mp3"
                await download.save_as(str(raw_dl))
                output_path.parent.mkdir(parents=True, exist_ok=True)
                raw_dl.replace(output_path)
                db.record_cost("suno_v6", 0.0, f"Suno v6 Cover ({account['name']})", job_id)
                return output_path

            # Download the latest captured CDN audio asset
            audio_url = captured_audio_urls[-1]
            async with httpx.AsyncClient(timeout=60.0, follow_redirects=True) as client:
                r = await client.get(audio_url)
                r.raise_for_status()
                output_path.parent.mkdir(parents=True, exist_ok=True)
                output_path.write_bytes(r.content)

            db.record_cost("suno_v6", 0.0, f"Suno v6 Cover ({account['name']})", job_id)
            logger.info("Suno v6 generated cover track -> %s", output_path.name)
            return output_path


suno_v6_pool = SunoV6ParallelPool()
