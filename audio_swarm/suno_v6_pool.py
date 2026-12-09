"""
Suno v6 Parallel Pool (audio_swarm/suno_v6_pool.py)
Supports both local persistent Playwright profiles AND serverless GitHub Actions execution
via `SUNO_COOKIES_JSON` or `SUNO_API_KEY`, with automatic credit-reserve protection.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx

from core.browser_manager import apply_stealth, browser_manager, human_pause
from core.config import TEMP_DIR, settings
from core.self_healer import self_healer
from core.session_manager import (
    DESKTOP_CHROME_UA,
    parse_playwright_storage_state,
    refresh_context_secret,
)
from database.models import ScriptPackage
from database.queue_db import db

logger = logging.getLogger("turath.suno_v6")


def _get_min_credits_reserve() -> int:
    raw = os.getenv("SUNO_MIN_CREDITS_RESERVE", "10").strip()
    try:
        return max(0, int(raw))
    except ValueError:
        return 10


def _parse_suno_cookies(raw: str) -> List[Dict[str, Any]]:
    """Parse Playwright storage_state JSON, cookie list JSON, or raw Cookie header string."""
    return list(parse_playwright_storage_state(raw, default_domain=".suno.com").get("cookies") or [])


async def _notify_low_credits(credits_left: int, min_reserve: int, source: str) -> None:
    msg = (
        f"⚠️ <b>تنبيه رصيد Suno ({source})</b>\n"
        f"الرصيد المتبقي <b>{credits_left}</b> أقل من الحد المحجوز (<b>{min_reserve}</b>).\n"
        "تم إيقاف استخدام Suno تلقائياً لحماية رصيدك واستُخدم المحرك البديل."
    )
    logger.warning(
        "Suno (%s) remaining credits (%d) < reserve (%d); protecting balance and skipping Suno.",
        source,
        credits_left,
        min_reserve,
    )
    try:
        from mobile.telegram_remote import telegram_remote

        if telegram_remote.is_configured:
            await telegram_remote.broadcast_alert(msg)
    except Exception as exc:
        logger.debug("Low-credit Telegram alert skipped: %s", exc)


class SunoV6ParallelPool:
    """Multi-account, multi-tab parallel Suno v6 Cover engine (local profiles + serverless Secrets)."""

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
        suno_cookies_raw = os.getenv("SUNO_COOKIES_JSON", "").strip()
        suno_api_key = os.getenv("SUNO_API_KEY", "").strip()

        # Smart UX safeguard: if user pasted Suno cookies into SUNO_API_KEY, route to cookie flow automatically
        if suno_api_key and (
            suno_api_key.startswith("[")
            or suno_api_key.startswith("{")
            or "__session=" in suno_api_key
            or "__client=" in suno_api_key
        ):
            if not suno_cookies_raw:
                suno_cookies_raw = suno_api_key
            suno_api_key = ""

        # 1. Optional external Suno REST API key (e.g. sunoapi.org)
        if suno_api_key:
            try:
                res = await self._generate_via_api_key(suno_api_key, script, output_path, job_id)
                if res:
                    return res
            except Exception as exc:
                logger.warning("SUNO_API_KEY generation failed: %s", exc)
                db.log_event("WARN", "suno_v6", f"SUNO_API_KEY failed: {exc}")

        # 2. Serverless GitHub Actions Playwright flow using SUNO_COOKIES_JSON secret
        if suno_cookies_raw:
            async with self._tab_sem:
                try:
                    res = await self._generate_via_cookies_json(
                        suno_cookies_raw, reference_audio, script, output_path, job_id
                    )
                    if res:
                        return res
                except Exception as exc:
                    logger.warning("SUNO_COOKIES_JSON Suno flow failed: %s", exc)
                    db.log_event("WARN", "suno_v6", f"SUNO_COOKIES_JSON failed: {exc}")

        # 3. Persistent local Playwright profiles (Windows / VPS / Termux)
        acc = self._next_account()
        if not acc:
            logger.info("No Suno API key, SUNO_COOKIES_JSON, or logged-in local Suno profile available; falling back.")
            return None

        async with self._tab_sem:
            try:
                return await self._run_cover_flow(acc, reference_audio, script, output_path, job_id)
            except Exception as exc:
                logger.error("Suno v6 cover failed on account %s: %s", acc["name"], exc)
                db.log_event("WARN", "suno_v6", f"Suno v6 cover failed on {acc['name']}: {exc}")
                return None

    async def _generate_via_api_key(
        self,
        api_key: str,
        script: ScriptPackage,
        output_path: Path,
        job_id: Optional[str],
    ) -> Optional[Path]:
        base_url = os.getenv("SUNO_API_BASE_URL", "https://api.sunoapi.org").strip().rstrip("/")
        min_reserve = _get_min_credits_reserve()
        headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}

        async with httpx.AsyncClient(timeout=60.0, follow_redirects=True) as client:
            # Check remaining credits before generating
            try:
                cr = await client.get(f"{base_url}/api/v1/generate/credit", headers=headers)
                if cr.status_code == 200:
                    cr_data = cr.json()
                    val = cr_data.get("data")
                    if isinstance(val, dict):
                        val = val.get("credits") or val.get("credits_left")
                    if isinstance(val, (int, float)):
                        credits_left = int(val)
                        logger.info("Suno API remaining credits: %d (reserve=%d)", credits_left, min_reserve)
                        if credits_left < min_reserve:
                            await _notify_low_credits(credits_left, min_reserve, "SUNO_API_KEY")
                            return None
            except Exception as exc:
                logger.debug("Suno API credit check skipped (%s)", exc)

            lyrics_payload = script.suno_lyrics_phonetic or script.lyrics_full_tashkeel
            style_prompt = (
                f"{script.suno_style_prompt}, complete new voice, crystal-clear Arabian vocals, "
                "immediate vocal entry, zero instrumental intro, no silence"
            )
            gen_resp = await client.post(
                f"{base_url}/api/v1/generate",
                headers=headers,
                json={
                    "customMode": True,
                    "instrumental": False,
                    "model": os.getenv("SUNO_API_MODEL", "V4_5").strip() or "V4_5",
                    "prompt": lyrics_payload,
                    "style": style_prompt[:200],
                    "title": f"Turath_{script.seed_id[-6:]}",
                },
            )
            gen_resp.raise_for_status()
            gen_json = gen_resp.json()
            task_id = (gen_json.get("data") or {}).get("taskId") or gen_json.get("taskId")
            if not task_id:
                raise RuntimeError(f"Suno API missing taskId: {gen_resp.text[:200]}")

            audio_url: Optional[str] = None
            for _ in range(45):
                await asyncio.sleep(3.0)
                rec_resp = await client.get(
                    f"{base_url}/api/v1/generate/record-info",
                    params={"taskId": task_id},
                    headers=headers,
                )
                if rec_resp.status_code != 200:
                    continue
                rec_data = rec_resp.json().get("data") or {}
                status = str(rec_data.get("status", "")).upper()
                if status in ("GENERATE_AUDIO_FAILED", "CREATE_TASK_FAILED", "SENSITIVE_WORD_ERROR", "FAILED"):
                    raise RuntimeError(f"Suno API generation failed ({status}): {rec_data.get('errorMessage', '')}")
                suno_list = (rec_data.get("response") or {}).get("sunoData") or []
                for item in suno_list:
                    cand = item.get("audioUrl") or item.get("streamAudioUrl")
                    if cand:
                        audio_url = cand
                        break
                if audio_url and status in ("SUCCESS", "FIRST_SUCCESS"):
                    break

            if not audio_url:
                raise TimeoutError(f"Timed out waiting for Suno API audio (taskId={task_id})")

            dl = await client.get(audio_url)
            dl.raise_for_status()
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_bytes(dl.content)
            db.record_cost("suno_api", 0.0, f"Suno API ({task_id})", job_id)
            logger.info("Suno API generated track -> %s", output_path.name)
            return output_path

    async def _generate_via_cookies_json(
        self,
        cookies_raw: str,
        reference_audio: Path,
        script: ScriptPackage,
        output_path: Path,
        job_id: Optional[str],
    ) -> Optional[Path]:
        from playwright.async_api import async_playwright

        storage_state = parse_playwright_storage_state(cookies_raw, default_domain=".suno.com")
        proxy_url = os.getenv("PUBLISHER_PROXY_URL", "").strip() or None
        min_reserve = _get_min_credits_reserve()

        async with async_playwright() as pw:
            launch_kw: Dict[str, Any] = {
                "headless": True,
                "ignore_default_args": ["--enable-automation"],
                "args": ["--disable-blink-features=AutomationControlled", "--no-sandbox", "--disable-dev-shm-usage"],
            }
            if proxy_url:
                launch_kw["proxy"] = {"server": proxy_url}
            browser = await pw.chromium.launch(**launch_kw)
            context = await browser.new_context(
                storage_state=storage_state,
                user_agent=DESKTOP_CHROME_UA,
                viewport={"width": 1366, "height": 860},
                locale="ar-SA",
                timezone_id="Asia/Riyadh",
            )
            try:
                page = await context.new_page()
                await apply_stealth(page)
                await page.goto("https://suno.com/create", wait_until="domcontentloaded", timeout=45000)
                await human_pause(1.8, 3.2)

                # Check remaining Suno credits via authenticated billing endpoint
                credits_left: Optional[int] = None
                try:
                    billing = await page.evaluate(
                        """async () => {
                            try {
                                const r = await fetch("https://studio-api.prod.suno.com/api/billing/info/", { credentials: "include" });
                                if (!r.ok) return null;
                                return await r.json();
                            } catch (_) { return null; }
                        }"""
                    )
                    if isinstance(billing, dict) and billing.get("total_credits_left") is not None:
                        credits_left = int(billing["total_credits_left"])
                except Exception as exc:
                    logger.debug("Suno billing check skipped: %s", exc)

                if credits_left is not None:
                    logger.info("Suno account remaining credits: %d (reserve=%d)", credits_left, min_reserve)
                    if credits_left < min_reserve:
                        await _notify_low_credits(credits_left, min_reserve, "SUNO_COOKIES_JSON")
                        return None

                return await self._run_cover_flow_on_page(
                    page=page,
                    account_name="suno_cookies_secret",
                    reference_audio=reference_audio,
                    script=script,
                    output_path=output_path,
                    job_id=job_id,
                    already_navigated=True,
                )
            finally:
                await refresh_context_secret(context, "SUNO_COOKIES_JSON")
                await context.close()
                await browser.close()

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
            return await self._run_cover_flow_on_page(
                page=page,
                account_name=account["name"],
                reference_audio=reference_audio,
                script=script,
                output_path=output_path,
                job_id=job_id,
                already_navigated=False,
            )

    async def _run_cover_flow_on_page(
        self,
        page: Any,
        account_name: str,
        reference_audio: Path,
        script: ScriptPackage,
        output_path: Path,
        job_id: Optional[str],
        already_navigated: bool = False,
    ) -> Optional[Path]:
        if not already_navigated:
            await page.goto("https://suno.com/create", wait_until="domcontentloaded", timeout=45000)
            await human_pause(1.8, 3.2)

        # 1. Enable Custom Mode
        await self_healer.locate_and_act(
            page, "suno_v6", "custom_mode_toggle", action="click", goal_hint="Toggle Suno Custom lyrics mode"
        )
        await human_pause(0.6, 1.4)

        # 2. Optional 46s Heritage Audio Reference -> Cover mode (falls back cleanly to pure Custom Mode if tier omits Cover)
        try:
            upload_clicked = await self_healer.locate_and_act(
                page,
                "suno_v6",
                "upload_audio_btn",
                action="click",
                goal_hint="Upload reference audio button",
                timeout_ms=4000,
            )
            if upload_clicked:
                await human_pause(0.8, 1.5)
                file_input = page.locator("input[type='file']").first
                await file_input.set_input_files(str(reference_audio))
                await asyncio.sleep(5.0)
                await self_healer.locate_and_act(
                    page,
                    "suno_v6",
                    "cover_mode_btn",
                    action="click",
                    goal_hint="Select Cover mode on uploaded audio",
                    timeout_ms=4000,
                )
                await human_pause(0.8, 1.5)
        except Exception as exc:
            logger.debug("Suno Cover upload unavailable/skipped on %s (%s); continuing in Custom lyrics mode.", account_name, exc)

        # Select v6/latest model if dropdown visible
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

        # Intercept generated clip IDs & audio CDN URLs while clicking Create
        captured_audio_urls: List[str] = []
        captured_clip_ids: List[str] = []

        async def _capture_generate_json(resp: Any) -> None:
            try:
                body = await resp.json()
                clips = body.get("clips") if isinstance(body, dict) else []
                if isinstance(clips, list):
                    for c in clips:
                        if isinstance(c, dict):
                            cid = str(c.get("id") or "").strip()
                            if cid and cid not in captured_clip_ids:
                                captured_clip_ids.append(cid)
                            au = str(c.get("audio_url") or "").strip()
                            if au and au.startswith("http"):
                                captured_audio_urls.append(au)
            except Exception:
                pass

        def _on_response(resp: Any) -> None:
            u = resp.url
            if any(ext in u for ext in (".mp3", ".wav", "cdn1.suno.ai", "cdn2.suno.ai")) and resp.status == 200:
                captured_audio_urls.append(u)
            elif "studio-api.prod.suno.com/api/generate" in u and resp.status in (200, 201):
                asyncio.create_task(_capture_generate_json(resp))

        page.on("response", _on_response)

        # 4. Trigger Create
        create_ok = await self_healer.locate_and_act(
            page, "suno_v6", "create_btn", action="click", goal_hint="Click Suno Create song button"
        )
        if not create_ok:
            raise RuntimeError("Could not click Suno Create button.")

        # 5. Wait up to 140s for clip feed MP3 URL or audio stream/download URL
        for step in range(35):
            await asyncio.sleep(4.0)
            if captured_audio_urls:
                break
            if captured_clip_ids:
                try:
                    ids_csv = ",".join(captured_clip_ids[:4])
                    feed_url = await page.evaluate(
                        """async (ids) => {
                            try {
                                const r = await fetch(`https://studio-api.prod.suno.com/api/feed/v2?ids=${encodeURIComponent(ids)}`, { credentials: "include" });
                                if (!r.ok) return "";
                                const d = await r.json();
                                const clips = Array.isArray(d) ? d : (d.clips || []);
                                for (const c of clips) {
                                    if (c && (c.status === "complete" || c.status === "streaming") && c.audio_url && c.audio_url.endsWith(".mp3")) {
                                        return c.audio_url;
                                    }
                                }
                            } catch (_) {}
                            return "";
                        }""",
                        ids_csv,
                    )
                    if feed_url and str(feed_url).startswith("http"):
                        captured_audio_urls.append(str(feed_url))
                        break
                except Exception:
                    pass
            dom_src = await page.evaluate(
                "() => { const a = document.querySelector('audio[src]'); return a ? a.src : ''; }"
            )
            if dom_src and dom_src.startswith("http"):
                captured_audio_urls.append(dom_src)
                break

        if not captured_audio_urls:
            async with page.expect_download(timeout=30000) as dl_info:
                await self_healer.locate_and_act(page, "suno_v6", "download_menu", action="click")
                await self_healer.locate_and_act(page, "suno_v6", "download_audio_item", action="click")
            download = await dl_info.value
            raw_dl = TEMP_DIR / f"suno_{uuid.uuid4().hex[:8]}.mp3"
            await download.save_as(str(raw_dl))
            output_path.parent.mkdir(parents=True, exist_ok=True)
            raw_dl.replace(output_path)
            db.record_cost("suno_v6", 0.0, f"Suno v6 Cover ({account_name})", job_id)
            return output_path

        audio_url = captured_audio_urls[-1]
        async with httpx.AsyncClient(timeout=60.0, follow_redirects=True) as client:
            r = await client.get(audio_url)
            r.raise_for_status()
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_bytes(r.content)

        db.record_cost("suno_v6", 0.0, f"Suno v6 Cover ({account_name})", job_id)
        logger.info("Suno v6 generated track (%s) -> %s", account_name, output_path.name)
        return output_path


suno_v6_pool = SunoV6ParallelPool()
