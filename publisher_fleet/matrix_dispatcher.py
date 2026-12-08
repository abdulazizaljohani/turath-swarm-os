"""
Module 7: Multi-Channel Anti-Ban Publisher Fleet (publisher_fleet/matrix_dispatcher.py)
Scales safely to 100-300 daily posts across 1 to 50+ specialized channel accounts:
  - Strict Priority per channel: (1) TikTok (mandatory primary) -> (2) YouTube Shorts -> (3) Instagram Reels
  - Isolated Persistent Chrome Profile + optional independent Proxy per account
  - Smart per-account daily cap (5-10/day) + Arabic Peak-Hour Scheduler (UTC+3) with random jitter
  - Per-platform Anti-Duplicate Mutation (subtle visual/metadata/caption variation)
  - Full Playwright upload automation integrated with Gemini Vision SelfHealer
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import subprocess
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from core.browser_manager import apply_stealth, browser_manager, human_pause, human_type
from core.config import PUBLISHED_DIR, TEMP_DIR, settings
from core.self_healer import self_healer
from database.models import ScriptPackage
from database.queue_db import db

logger = logging.getLogger("turath.publisher")

PLATFORM_PRIORITY = ("tiktok", "youtube_shorts", "instagram_reels")


def compute_next_arabic_peak_slot(last_post_iso: Optional[str] = None) -> datetime:
    """
    Compute next safe publish timestamp aligned to Arabic Peak Hours (UTC+3: 13-16 & 19-01)
    with randomized human jitter intervals (45-115 minutes).
    """
    riyadh_tz = timezone(timedelta(hours=3))
    now_riyadh = datetime.now(riyadh_tz)
    peak_hours = set(settings.get("fleet_publisher", "arabic_peak_hours_utc3", default=[13, 14, 15, 16, 19, 20, 21, 22, 23, 0, 1]))
    min_gap = int(settings.get("fleet_publisher", "min_interval_minutes", default=45))
    max_gap = int(settings.get("fleet_publisher", "max_interval_minutes", default=115))
    jitter_min = random.randint(min_gap, max_gap)

    candidate = now_riyadh + timedelta(minutes=random.randint(1, 8))
    if last_post_iso:
        try:
            last_dt = datetime.strptime(last_post_iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).astimezone(riyadh_tz)
            earliest = last_dt + timedelta(minutes=jitter_min)
            if earliest > candidate:
                candidate = earliest
        except Exception:
            pass

    # Advance to nearest Arabic peak hour if currently off-peak
    for _ in range(24):
        if candidate.hour in peak_hours:
            break
        candidate = (candidate + timedelta(hours=1)).replace(minute=random.randint(3, 52), second=random.randint(0, 59))
    return candidate.astimezone(timezone.utc)


def mutate_video_for_platform(src_video: Path, platform: str, job_id: str) -> Path:
    """
    Apply imperceptible per-platform perceptual & container fingerprint mutation:
    - Micro crop/scale jitter (2px), +0.4% brightness/contrast micro-variation
    - Unique platform metadata tags & stripped source encoder fingerprint
    Prevents TikTok / YouTube Shorts / Instagram Reels from flagging cross-posts as duplicate.
    """
    ffmpeg = settings.resolve_ffmpeg()
    out_path = PUBLISHED_DIR / f"{job_id}_{platform}_{uuid.uuid4().hex[:6]}.mp4"
    out_path.parent.mkdir(parents=True, exist_ok=True)

    if not settings.get("fleet_publisher", "enable_anti_duplicate_mutation", default=True):
        out_path.write_bytes(src_video.read_bytes())
        return out_path

    unique_comment = f"turath-{platform}-{uuid.uuid4().hex[:10]}"

    # Platform #1 (TikTok): original master is already unique -> fast lossless metadata strip & re-tag (~0.15s)
    if platform == "tiktok":
        cmd = [
            ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(src_video),
            "-c", "copy",
            "-map_metadata", "-1",
            "-metadata", f"comment={unique_comment}",
            "-movflags", "+faststart",
            str(out_path),
        ]
        subprocess.run(cmd, check=True, timeout=30)
        return out_path

    # Platforms #2 & #3 (YouTube Shorts & Instagram Reels): subtle imperceptible pixel + metadata delta
    crop_dx = {"youtube_shorts": 2, "instagram_reels": 4}.get(platform, 2)
    b_shift = {"youtube_shorts": -0.003, "instagram_reels": 0.004}.get(platform, 0.001)
    s_mult = {"youtube_shorts": 0.996, "instagram_reels": 1.008}.get(platform, 1.002)

    vf = (
        f"crop=1080-{crop_dx}:1920-{crop_dx}:{crop_dx//2}:{crop_dx//2},"
        "scale=1080:1920:flags=bilinear,"
        f"eq=brightness={b_shift:.4f}:saturation={s_mult:.4f},format=yuv420p"
    )
    enc_name = settings.detect_hw_encoder()
    enc_args = (
        settings.encoder_args()
        if enc_name != "libx264"
        else ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "21", "-pix_fmt", "yuv420p"]
    )
    cmd = [
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
        "-i", str(src_video),
        "-vf", vf,
        *enc_args,
        "-c:a", "copy",
        "-map_metadata", "-1",
        "-metadata", f"comment={unique_comment}",
        "-movflags", "+faststart",
        str(out_path),
    ]
    subprocess.run(cmd, check=True, timeout=90)
    return out_path


def format_platform_caption(script: ScriptPackage, platform: str) -> Tuple[str, str]:
    """Generate platform-unique title/caption, randomized hashtag subset, and studio signature."""
    m = script.metadata
    sig = os.getenv(
        "STUDIO_SIGNATURE",
        "🎙️ إنتاج: استديو عبدالعزيز الجهني | لطلب الشيلات والأناشيد: 0550039643",
    ).strip()
    brand_tag = "#استديو_عبدالعزيز_الجهني"

    if platform == "tiktok":
        tags = list(m.tiktok_hashtags)
        random.shuffle(tags)
        if brand_tag not in tags:
            tags.insert(0, brand_tag)
        caption = f"{m.tiktok_title}\n{sig}\n{' '.join(tags[:6])}"
        return m.tiktok_title, caption
    if platform == "youtube_shorts":
        tags = list(m.youtube_hashtags)
        if "#Shorts" not in tags:
            tags.insert(0, "#Shorts")
        if brand_tag not in tags:
            tags.append(brand_tag)
        desc = f"{m.youtube_description}\n\n{sig}\n\n{' '.join(tags[:6])}"
        return m.youtube_title[:95], desc
    # instagram_reels
    tags = list(m.instagram_hashtags)
    random.shuffle(tags)
    if brand_tag not in tags:
        tags.insert(0, brand_tag)
    caption = f"{m.instagram_caption}\n{sig}\n.\n{' '.join(tags[:8])}"
    return m.tiktok_title, caption


class MatrixFleetDispatcher:
    """Anti-Ban Multi-Channel Publisher Fleet supporting 1-50+ accounts across TikTok -> YouTube -> Instagram."""

    def select_eligible_accounts(self, region: str) -> List[Dict[str, Any]]:
        """
        Pick at most one eligible account per platform strictly ordered:
        1. TikTok (Priority #1) -> 2. YouTube Shorts -> 3. Instagram Reels.
        Prefers niche-matched accounts with remaining daily safety cap & lowest posts_today.
        """
        all_pubs = db.list_accounts(role="publisher")
        chosen: List[Dict[str, Any]] = []
        for platform in PLATFORM_PRIORITY:
            candidates = [
                a for a in all_pubs
                if a["platform"] == platform
                and a["enabled"]
                and a["is_logged_in"]
                and int(a["posts_today"]) < int(a["daily_cap"])
                and (a["niche_region"] in ("all", "", region))
            ]
            if not candidates:
                # Fallback to any enabled logged-in account on that platform with spare quota
                candidates = [
                    a for a in all_pubs
                    if a["platform"] == platform
                    and a["enabled"]
                    and a["is_logged_in"]
                    and int(a["posts_today"]) < int(a["daily_cap"])
                ]
            if candidates:
                candidates.sort(key=lambda a: (0 if a["niche_region"] == region else 1, int(a["posts_today"])))
                chosen.append(candidates[0])
        return chosen

    async def dispatch_job(
        self,
        job_id: str,
        final_video_path: Path,
        script: ScriptPackage,
        publish_immediately: bool = True,
    ) -> List[Dict[str, Any]]:
        """
        Distribute a QA-approved video across TikTok -> YouTube Shorts -> Instagram Reels
        with isolated profiles, proxies, daily anti-ban caps, and per-platform mutations.
        """
        accounts = self.select_eligible_accounts(script.region)
        results: List[Dict[str, Any]] = []

        if not accounts:
            db.log_event(
                "INFO",
                "publisher",
                f"Job {job_id} ready for publish — waiting for logged-in TikTok/YouTube/Instagram fleet accounts.",
                {"job_id": job_id},
            )
            db.update_job(job_id, stage="ready_to_publish", worker_id=None)
            return results

        db.update_job(job_id, stage="publishing")

        for acc in accounts:
            platform = acc["platform"]
            title, caption = format_platform_caption(script, platform)
            mutated_path = await asyncio.to_thread(mutate_video_for_platform, final_video_path, platform, job_id)
            sched_dt = compute_next_arabic_peak_slot(acc.get("last_post_at"))

            record_id = db.add_publish_record(
                {
                    "job_id": job_id,
                    "account_id": acc["account_id"],
                    "platform": platform,
                    "status": "uploading" if publish_immediately else "scheduled",
                    "scheduled_for": sched_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "caption": caption,
                    "mutated_video_path": str(mutated_path),
                }
            )

            if not publish_immediately:
                results.append({"record_id": record_id, "platform": platform, "status": "scheduled"})
                continue

            try:
                published_url = await self._upload_to_platform(acc, mutated_path, title, caption)
                now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                db.update_publish_record(
                    record_id,
                    status="published",
                    published_url=published_url,
                    published_at=now_iso,
                )
                db.increment_account_post(acc["account_id"])
                db.log_event(
                    "INFO",
                    "publisher",
                    f"Published {job_id} to {platform} ({acc['name']}): {published_url}",
                    {"job_id": job_id, "platform": platform, "url": published_url},
                )
                results.append({"record_id": record_id, "platform": platform, "status": "published", "url": published_url})
            except Exception as exc:
                logger.error("Publish failed on %s (%s): %s", platform, acc["name"], exc)
                db.update_publish_record(record_id, status="failed", error_msg=str(exc))
                db.log_event("WARN", "publisher", f"Publish failed on {platform} ({acc['name']}): {exc}")
                results.append({"record_id": record_id, "platform": platform, "status": "failed", "error": str(exc)})

            # Human anti-ban pause between cross-platform posts
            await human_pause(
                float(settings.get("fleet_publisher", "human_jitter_sec_min", default=2.5)),
                float(settings.get("fleet_publisher", "human_jitter_sec_max", default=7.5)),
            )

        any_published = any(r.get("status") == "published" for r in results)
        db.update_job(job_id, stage="published" if any_published else "ready_to_publish", worker_id=None)

        # Zero-Storage Guarantee: immediately shred & delete video/audio/mutated files once published
        if any_published and settings.get("system", "zero_storage_auto_purge", default=True):
            from core.zero_storage import purge_job_media

            purge_info = purge_job_media(job_id, extra_paths=[final_video_path])
            db.log_event(
                "INFO",
                "zero_storage",
                f"Auto-deleted published media for {job_id} ({purge_info['reclaimed_mb']} MB reclaimed, 0 MB kept).",
                {"job_id": job_id, **purge_info},
            )
        return results

    async def _upload_to_platform(
        self, account: Dict[str, Any], video_path: Path, title: str, caption: str
    ) -> str:
        platform = account["platform"]
        if platform == "tiktok":
            return await self._upload_tiktok(account, video_path, caption)
        if platform == "youtube_shorts":
            return await self._upload_youtube_shorts(account, video_path, title, caption)
        if platform == "instagram_reels":
            return await self._upload_instagram_reels(account, video_path, caption)
        raise ValueError(f"Unsupported publisher platform: {platform}")

    async def _upload_tiktok(self, account: Dict[str, Any], video_path: Path, caption: str) -> str:
        async with browser_manager.open_context(
            account["profile_dir"], headless=True, proxy_url=account.get("proxy_url")
        ) as ctx:
            page = await ctx.new_page()
            await apply_stealth(page)
            await page.goto("https://www.tiktok.com/tiktokstudio/upload", wait_until="domcontentloaded", timeout=60000)
            await human_pause(2.0, 4.0)

            file_input = page.locator("input[type='file']").first
            await file_input.set_input_files(str(video_path))
            await asyncio.sleep(10.0)

            await self_healer.locate_and_act(
                page, "tiktok", "caption_editor", action="click", goal_hint="Focus TikTok caption box"
            )
            await page.keyboard.press("Control+A")
            await human_type(page, caption[:2000])
            await human_pause(1.5, 3.0)

            posted = await self_healer.locate_and_act(
                page, "tiktok", "post_btn", action="click", goal_hint="Click TikTok Post video button"
            )
            if not posted:
                raise RuntimeError("TikTok Post button unavailable (session expired or UI changed).")
            await human_pause(1.5, 3.0)
            await self_healer.locate_and_act(page, "tiktok", "confirm_modal_btn", action="click", timeout_ms=4000)
            await asyncio.sleep(6.0)
            return page.url or "https://www.tiktok.com/tiktokstudio/content"

    async def _upload_youtube_shorts(
        self, account: Dict[str, Any], video_path: Path, title: str, description: str
    ) -> str:
        async with browser_manager.open_context(
            account["profile_dir"], headless=True, proxy_url=account.get("proxy_url")
        ) as ctx:
            page = await ctx.new_page()
            await apply_stealth(page)
            await page.goto("https://studio.youtube.com", wait_until="domcontentloaded", timeout=60000)
            await human_pause(2.0, 4.0)

            await self_healer.locate_and_act(page, "youtube_shorts", "create_btn", action="click")
            await human_pause(0.8, 1.6)
            await self_healer.locate_and_act(page, "youtube_shorts", "upload_item", action="click")
            await human_pause(1.0, 2.0)

            await page.locator("input[type='file']").first.set_input_files(str(video_path))
            await asyncio.sleep(8.0)

            await self_healer.locate_and_act(page, "youtube_shorts", "title_input", action="fill", value=title[:98])
            await self_healer.locate_and_act(page, "youtube_shorts", "description_input", action="fill", value=description[:4500])
            await self_healer.locate_and_act(page, "youtube_shorts", "not_for_kids_radio", action="click", timeout_ms=5000)

            for _ in range(3):
                await self_healer.locate_and_act(page, "youtube_shorts", "next_btn", action="click")
                await human_pause(1.0, 2.0)

            await self_healer.locate_and_act(page, "youtube_shorts", "public_radio", action="click")
            await human_pause(1.0, 2.0)
            await self_healer.locate_and_act(page, "youtube_shorts", "publish_btn", action="click")
            await asyncio.sleep(5.0)

            link = await page.evaluate(
                "() => { const a = document.querySelector('a[href*=\"youtu\"]'); return a ? a.href : ''; }"
            )
            return link or "https://studio.youtube.com"

    async def _upload_instagram_reels(self, account: Dict[str, Any], video_path: Path, caption: str) -> str:
        async with browser_manager.open_context(
            account["profile_dir"], headless=True, proxy_url=account.get("proxy_url")
        ) as ctx:
            page = await ctx.new_page()
            await apply_stealth(page)
            await page.goto("https://www.instagram.com/", wait_until="domcontentloaded", timeout=60000)
            await human_pause(2.0, 4.0)

            await self_healer.locate_and_act(page, "instagram_reels", "create_nav_btn", action="click")
            await human_pause(1.2, 2.5)
            await page.locator("input[type='file']").first.set_input_files(str(video_path))
            await asyncio.sleep(6.0)

            await self_healer.locate_and_act(page, "instagram_reels", "next_btn", action="click")
            await human_pause(1.2, 2.0)
            await self_healer.locate_and_act(page, "instagram_reels", "next_btn", action="click")
            await human_pause(1.2, 2.0)

            await self_healer.locate_and_act(page, "instagram_reels", "caption_textarea", action="click")
            await human_type(page, caption[:2000])
            await human_pause(1.0, 2.0)
            await self_healer.locate_and_act(page, "instagram_reels", "share_btn", action="click")
            await asyncio.sleep(8.0)
            return page.url or "https://www.instagram.com/"


fleet_dispatcher = MatrixFleetDispatcher()
