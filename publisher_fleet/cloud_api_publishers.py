"""
Serverless 3-Platform Cloud Publisher for GitHub Actions (publisher_fleet/cloud_api_publishers.py)
Publishes strictly in priority order:
  1. TikTok (Priority #1)      — Official TikTok Content Posting API v2 OR TIKTOK_COOKIES_JSON Playwright Stealth
  2. YouTube Shorts (#2)       — Official YouTube Data API v3 (OAuth Refresh Token) OR YOUTUBE_COOKIES_JSON Playwright
  3. Instagram Reels (#3)      — Official Meta Instagram Graph API (ephemeral temp URL auto-deleted!) OR INSTAGRAM_COOKIES_JSON
Applies per-platform anti-duplicate mutation and IMMEDIATELY SHREDS all media files after publishing
so ZERO bytes remain on GitHub or disk!
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import subprocess
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx

from core.browser_manager import apply_stealth, human_pause, human_type
from core.self_healer import self_healer
from core.zero_storage import purge_job_media
from database.models import ScriptPackage
from publisher_fleet.matrix_dispatcher import (
    PLATFORM_PRIORITY,
    format_platform_caption,
    mutate_video_for_platform,
)

logger = logging.getLogger("turath.cloud_pub")


async def _upload_via_cookies_playwright(
    platform: str,
    cookies_json: str,
    video_path: Path,
    title: str,
    caption: str,
) -> str:
    """Headless Playwright Stealth publisher using encrypted GitHub Secret cookie JSON + optional proxy."""
    from playwright.async_api import async_playwright

    cookies = json.loads(cookies_json)
    if isinstance(cookies, dict) and "cookies" in cookies:
        cookies = cookies["cookies"]

    proxy_url = os.getenv("PUBLISHER_PROXY_URL", "").strip() or None
    async with async_playwright() as pw:
        launch_kw: Dict[str, Any] = {
            "headless": True,
            "args": ["--disable-blink-features=AutomationControlled", "--no-sandbox", "--disable-dev-shm-usage"],
        }
        if proxy_url:
            launch_kw["proxy"] = {"server": proxy_url}
        browser = await pw.chromium.launch(**launch_kw)
        context = await browser.new_context(
            viewport={"width": 1366, "height": 860},
            locale="ar-SA",
            timezone_id="Asia/Riyadh",
        )
        try:
            normalized = []
            for c in cookies:
                item = {
                    "name": c["name"],
                    "value": c["value"],
                    "domain": c.get("domain", ""),
                    "path": c.get("path", "/"),
                }
                if c.get("secure") is not None:
                    item["secure"] = bool(c["secure"])
                if c.get("httpOnly") is not None:
                    item["httpOnly"] = bool(c["httpOnly"])
                ss = str(c.get("sameSite", "Lax")).capitalize()
                if ss in ("Strict", "Lax", "None"):
                    item["sameSite"] = ss
                normalized.append(item)
            await context.add_cookies(normalized)

            page = await context.new_page()
            await apply_stealth(page)

            if platform == "tiktok":
                await page.goto("https://www.tiktok.com/tiktokstudio/upload", wait_until="domcontentloaded", timeout=60000)
                await human_pause(2.0, 4.0)
                await page.locator("input[type='file']").first.set_input_files(str(video_path))
                await asyncio.sleep(10.0)
                await self_healer.locate_and_act(page, "tiktok", "caption_editor", action="click")
                await page.keyboard.press("Control+A")
                await human_type(page, caption[:2000])
                await human_pause(1.5, 3.0)
                ok = await self_healer.locate_and_act(page, "tiktok", "post_btn", action="click")
                if not ok:
                    raise RuntimeError("TikTok Post button not found (refresh TIKTOK_COOKIES_JSON or use TIKTOK_ACCESS_TOKEN)")
                await self_healer.locate_and_act(page, "tiktok", "confirm_modal_btn", action="click", timeout_ms=4000)
                await asyncio.sleep(6.0)
                return page.url or "https://www.tiktok.com/tiktokstudio/content"

            if platform == "youtube_shorts":
                await page.goto("https://studio.youtube.com", wait_until="domcontentloaded", timeout=60000)
                await human_pause(2.0, 4.0)
                await self_healer.locate_and_act(page, "youtube_shorts", "create_btn", action="click")
                await self_healer.locate_and_act(page, "youtube_shorts", "upload_item", action="click")
                await page.locator("input[type='file']").first.set_input_files(str(video_path))
                await asyncio.sleep(8.0)
                await self_healer.locate_and_act(page, "youtube_shorts", "title_input", action="fill", value=title[:98])
                await self_healer.locate_and_act(page, "youtube_shorts", "description_input", action="fill", value=caption[:4500])
                await self_healer.locate_and_act(page, "youtube_shorts", "not_for_kids_radio", action="click", timeout_ms=4000)
                for _ in range(3):
                    await self_healer.locate_and_act(page, "youtube_shorts", "next_btn", action="click")
                    await human_pause(1.0, 2.0)
                await self_healer.locate_and_act(page, "youtube_shorts", "public_radio", action="click")
                await self_healer.locate_and_act(page, "youtube_shorts", "publish_btn", action="click")
                await asyncio.sleep(5.0)
                link = await page.evaluate("() => { const a = document.querySelector('a[href*=\"youtu\"]'); return a ? a.href : ''; }")
                return link or "https://studio.youtube.com"

            # instagram_reels
            await page.goto("https://www.instagram.com/", wait_until="domcontentloaded", timeout=60000)
            await human_pause(2.0, 4.0)
            await self_healer.locate_and_act(page, "instagram_reels", "create_nav_btn", action="click")
            await page.locator("input[type='file']").first.set_input_files(str(video_path))
            await asyncio.sleep(6.0)
            await self_healer.locate_and_act(page, "instagram_reels", "next_btn", action="click")
            await self_healer.locate_and_act(page, "instagram_reels", "next_btn", action="click")
            await self_healer.locate_and_act(page, "instagram_reels", "caption_textarea", action="click")
            await human_type(page, caption[:2000])
            await self_healer.locate_and_act(page, "instagram_reels", "share_btn", action="click")
            await asyncio.sleep(8.0)
            return page.url or "https://www.instagram.com/"
        finally:
            await context.close()
            await browser.close()


# ---------------- 1. TIKTOK (PRIORITY #1) ----------------

async def publish_tiktok_cloud(video_path: Path, title: str, caption: str) -> Dict[str, Any]:
    """Publish to TikTok via Official Content Posting API v2, falling back to TIKTOK_COOKIES_JSON."""
    access_token = os.getenv("TIKTOK_ACCESS_TOKEN", "").strip()
    if access_token:
        video_bytes = video_path.read_bytes()
        size = len(video_bytes)
        headers = {"Authorization": f"Bearer {access_token}", "Content-Type": "application/json; charset=UTF-8"}
        async with httpx.AsyncClient(timeout=120.0) as client:
            init_resp = await client.post(
                "https://open.tiktokapis.com/v2/post/publish/video/init/",
                headers=headers,
                json={
                    "post_info": {
                        "title": caption[:2200],
                        "privacy_level": os.getenv("TIKTOK_PRIVACY_LEVEL", "PUBLIC_TO_EVERYONE"),
                        "disable_duet": False,
                        "disable_comment": False,
                        "disable_stitch": False,
                    },
                    "source_info": {
                        "source": "FILE_UPLOAD",
                        "video_size": size,
                        "chunk_size": size,
                        "total_chunk_count": 1,
                    },
                },
            )
            init_resp.raise_for_status()
            data = init_resp.json().get("data") or {}
            upload_url = data.get("upload_url")
            publish_id = data.get("publish_id", "")
            if not upload_url:
                raise RuntimeError(f"TikTok API init missing upload_url: {init_resp.text[:200]}")

            put_resp = await client.put(
                upload_url,
                headers={
                    "Content-Type": "video/mp4",
                    "Content-Length": str(size),
                    "Content-Range": f"bytes 0-{size - 1}/{size}",
                },
                content=video_bytes,
            )
            put_resp.raise_for_status()
            return {
                "platform": "tiktok",
                "method": "official_api_v2",
                "status": "published",
                "publish_id": publish_id,
                "url": f"https://www.tiktok.com/@me?publish_id={publish_id}",
            }

    cookies_json = os.getenv("TIKTOK_COOKIES_JSON", "").strip()
    if cookies_json:
        url = await _upload_via_cookies_playwright("tiktok", cookies_json, video_path, title, caption)
        return {"platform": "tiktok", "method": "playwright_cookies", "status": "published", "url": url}

    return {"platform": "tiktok", "status": "skipped", "reason": "Set TIKTOK_ACCESS_TOKEN or TIKTOK_COOKIES_JSON in GitHub Secrets"}


# ---------------- 2. YOUTUBE SHORTS (PRIORITY #2) ----------------

async def publish_youtube_shorts_cloud(video_path: Path, title: str, description: str) -> Dict[str, Any]:
    """Publish to YouTube Shorts via Official YouTube Data API v3 (OAuth Refresh Token) or cookies."""
    cid = os.getenv("YOUTUBE_CLIENT_ID", "").strip()
    csec = os.getenv("YOUTUBE_CLIENT_SECRET", "").strip()
    rtok = os.getenv("YOUTUBE_REFRESH_TOKEN", "").strip()

    if cid and csec and rtok:
        async with httpx.AsyncClient(timeout=180.0) as client:
            # Exchange refresh token for fresh OAuth2 access token
            tok_resp = await client.post(
                "https://oauth2.googleapis.com/token",
                data={
                    "client_id": cid,
                    "client_secret": csec,
                    "refresh_token": rtok,
                    "grant_type": "refresh_token",
                },
            )
            tok_resp.raise_for_status()
            access_token = tok_resp.json()["access_token"]

            video_bytes = video_path.read_bytes()
            clean_title = title if "#Shorts" in title else f"{title[:90]} #Shorts"
            meta = {
                "snippet": {
                    "title": clean_title[:98],
                    "description": description[:4800],
                    "categoryId": "23",  # Comedy
                },
                "status": {
                    "privacyStatus": os.getenv("YOUTUBE_PRIVACY_STATUS", "public"),
                    "selfDeclaredMadeForKids": False,
                },
            }

            # Start resumable upload session
            init_r = await client.post(
                "https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status",
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "Content-Type": "application/json; charset=UTF-8",
                    "X-Upload-Content-Length": str(len(video_bytes)),
                    "X-Upload-Content-Type": "video/mp4",
                },
                json=meta,
            )
            init_r.raise_for_status()
            upload_loc = init_r.headers["Location"]

            up_r = await client.put(
                upload_loc,
                headers={"Content-Type": "video/mp4", "Content-Length": str(len(video_bytes))},
                content=video_bytes,
            )
            up_r.raise_for_status()
            vid_id = up_r.json().get("id", "")
            return {
                "platform": "youtube_shorts",
                "method": "official_youtube_api_v3",
                "status": "published",
                "video_id": vid_id,
                "url": f"https://youtube.com/shorts/{vid_id}" if vid_id else "https://studio.youtube.com",
            }

    cookies_json = os.getenv("YOUTUBE_COOKIES_JSON", "").strip()
    if cookies_json:
        url = await _upload_via_cookies_playwright("youtube_shorts", cookies_json, video_path, title, description)
        return {"platform": "youtube_shorts", "method": "playwright_cookies", "status": "published", "url": url}

    return {
        "platform": "youtube_shorts",
        "status": "skipped",
        "reason": "Set YOUTUBE_CLIENT_ID + YOUTUBE_CLIENT_SECRET + YOUTUBE_REFRESH_TOKEN (or YOUTUBE_COOKIES_JSON) in GitHub Secrets",
    }


# ---------------- 3. INSTAGRAM REELS (PRIORITY #3) ----------------

async def _upload_ephemeral_temp_url(video_path: Path) -> tuple[str, Optional[str]]:
    """
    Create a short-lived HTTPS download URL exclusively for Instagram Graph API ingestion,
    returning (public_https_url, optional_github_release_tag_to_delete_immediately).
    Zero files are retained permanently.
    """
    # Primary: ephemeral tmpfiles.org (auto-deletes in 60 min; zero GitHub storage touched!)
    try:
        async with httpx.AsyncClient(timeout=90.0) as client:
            with video_path.open("rb") as fh:
                r = await client.post("https://tmpfiles.org/api/v1/upload", files={"file": (video_path.name, fh, "video/mp4")})
            if r.status_code == 200:
                raw_url = r.json().get("data", {}).get("url", "")
                if raw_url:
                    direct_url = raw_url.replace("tmpfiles.org/", "tmpfiles.org/dl/")
                    return direct_url, None
    except Exception as exc:
        logger.debug("Ephemeral tmpfiles stage skipped (%s); falling back to self-deleting GitHub release asset.", exc)

    # Secondary: temporary GitHub Release asset that gets HARD-DELETED immediately in finally:
    gh_repo = os.getenv("GITHUB_REPOSITORY", "").strip()
    gh_tok = os.getenv("GITHUB_TOKEN", "").strip()
    if gh_repo and gh_tok:
        tag = f"tmp-ig-{uuid.uuid4().hex[:8]}"
        headers = {"Authorization": f"Bearer {gh_tok}", "Accept": "application/vnd.github+json"}
        async with httpx.AsyncClient(timeout=120.0) as client:
            rel = await client.post(
                f"https://api.github.com/repos/{gh_repo}/releases",
                headers=headers,
                json={"tag_name": tag, "name": tag, "draft": False, "prerelease": True},
            )
            rel.raise_for_status()
            rel_data = rel.json()
            upload_base = rel_data["upload_url"].split("{")[0]
            up = await client.post(
                f"{upload_base}?name={video_path.name}",
                headers={**headers, "Content-Type": "video/mp4"},
                content=video_path.read_bytes(),
            )
            up.raise_for_status()
            return up.json()["browser_download_url"], f"{rel_data['id']}:{tag}"

    raise RuntimeError("Could not create ephemeral HTTPS video URL for Instagram Graph API.")


async def _delete_temp_github_release(release_ref: Optional[str]) -> None:
    if not release_ref:
        return
    gh_repo = os.getenv("GITHUB_REPOSITORY", "").strip()
    gh_tok = os.getenv("GITHUB_TOKEN", "").strip()
    if not gh_repo or not gh_tok:
        return
    rel_id, tag = release_ref.split(":", 1)
    headers = {"Authorization": f"Bearer {gh_tok}", "Accept": "application/vnd.github+json"}
    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            await client.delete(f"https://api.github.com/repos/{gh_repo}/releases/{rel_id}", headers=headers)
            await client.delete(f"https://api.github.com/repos/{gh_repo}/git/refs/tags/{tag}", headers=headers)
        logger.info("Deleted temporary Instagram staging release %s (0 bytes kept on GitHub).", tag)
    except Exception as exc:
        logger.warning("Failed deleting temp staging release %s: %s", tag, exc)


async def publish_instagram_reels_cloud(video_path: Path, title: str, caption: str) -> Dict[str, Any]:
    """Publish to Instagram Reels via Official Meta Graph API (with immediate temp-asset deletion) or cookies."""
    ig_token = os.getenv("IG_ACCESS_TOKEN", "").strip()
    ig_user_id = os.getenv("IG_USER_ID", "").strip()

    if ig_token and ig_user_id:
        release_ref: Optional[str] = None
        try:
            public_video_url, release_ref = await _upload_ephemeral_temp_url(video_path)
            async with httpx.AsyncClient(timeout=60.0) as client:
                # 1. Create REELS media container
                create_r = await client.post(
                    f"https://graph.facebook.com/v21.0/{ig_user_id}/media",
                    data={
                        "media_type": "REELS",
                        "video_url": public_video_url,
                        "caption": caption[:2200],
                        "share_to_feed": "true",
                        "access_token": ig_token,
                    },
                )
                create_r.raise_for_status()
                creation_id = create_r.json()["id"]

                # 2. Poll container until Instagram finishes ingesting video
                for _ in range(30):
                    await asyncio.sleep(4.0)
                    st_r = await client.get(
                        f"https://graph.facebook.com/v21.0/{creation_id}",
                        params={"fields": "status_code", "access_token": ig_token},
                    )
                    code = st_r.json().get("status_code", "")
                    if code == "FINISHED":
                        break
                    if code == "ERROR":
                        raise RuntimeError(f"Instagram container ingestion error: {st_r.text}")

                # 3. Publish Reel live
                pub_r = await client.post(
                    f"https://graph.facebook.com/v21.0/{ig_user_id}/media_publish",
                    data={"creation_id": creation_id, "access_token": ig_token},
                )
                pub_r.raise_for_status()
                media_id = pub_r.json().get("id", "")

                perm_r = await client.get(
                    f"https://graph.facebook.com/v21.0/{media_id}",
                    params={"fields": "permalink", "access_token": ig_token},
                )
                permalink = perm_r.json().get("permalink") or f"https://www.instagram.com/reel/{media_id}/"
                return {
                    "platform": "instagram_reels",
                    "method": "official_ig_graph_api",
                    "status": "published",
                    "media_id": media_id,
                    "url": permalink,
                }
        finally:
            await _delete_temp_github_release(release_ref)

    cookies_json = os.getenv("INSTAGRAM_COOKIES_JSON", "").strip()
    if cookies_json:
        url = await _upload_via_cookies_playwright("instagram_reels", cookies_json, video_path, title, caption)
        return {"platform": "instagram_reels", "method": "playwright_cookies", "status": "published", "url": url}

    return {
        "platform": "instagram_reels",
        "status": "skipped",
        "reason": "Set IG_ACCESS_TOKEN + IG_USER_ID (or INSTAGRAM_COOKIES_JSON) in GitHub Secrets",
    }


# ---------------- ORDERED 3-PLATFORM PIPELINE + ZERO-STORAGE SHREDDER ----------------

async def publish_to_all_three_and_purge(
    job_id: str,
    final_video_path: Path,
    script: ScriptPackage,
    seed_audio_path: Optional[Path] = None,
    dry_run: bool = False,
    auto_purge: bool = True,
) -> Dict[str, Any]:
    """
    Publish strictly in order:
      1) TikTok -> 2) YouTube Shorts -> 3) Instagram Reels
    Applying anti-duplicate mutation per platform, and unconditionally shredding ALL video/audio/temp
    files in `finally:` so ZERO storage is retained after publishing!
    """
    results: List[Dict[str, Any]] = []
    mutated_files: List[Path] = []

    try:
        for platform in PLATFORM_PRIORITY:
            title, caption = format_platform_caption(script, platform)
            mutated = await asyncio.to_thread(mutate_video_for_platform, final_video_path, platform, job_id)
            mutated_files.append(mutated)

            if dry_run:
                results.append(
                    {
                        "platform": platform,
                        "status": "dry_run_ready",
                        "title": title,
                        "mutated_size_mb": round(mutated.stat().st_size / (1024 * 1024), 2),
                    }
                )
                continue

            try:
                if platform == "tiktok":
                    res = await publish_tiktok_cloud(mutated, title, caption)
                elif platform == "youtube_shorts":
                    res = await publish_youtube_shorts_cloud(mutated, title, caption)
                else:
                    res = await publish_instagram_reels_cloud(mutated, title, caption)
                results.append(res)
            except Exception as exc:
                logger.error("Cloud publish failed on %s: %s", platform, exc)
                results.append({"platform": platform, "status": "failed", "error": str(exc)})
            finally:
                # Immediately delete this platform's mutated copy before moving to next platform
                mutated.unlink(missing_ok=True)
    finally:
        purge_stats = {"deleted_items": 0, "reclaimed_mb": 0.0}
        if auto_purge:
            purge_stats = purge_job_media(
                job_id=job_id,
                extra_paths=[final_video_path] + mutated_files,
                purge_seed_audio=seed_audio_path,
            )

    return {
        "job_id": job_id,
        "publish_order": list(PLATFORM_PRIORITY),
        "results": results,
        "purge": purge_stats,
    }
