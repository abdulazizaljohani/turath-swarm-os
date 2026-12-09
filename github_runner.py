"""
Serverless GitHub Actions Zero-Storage Runner (github_runner.py)
Executes a complete autonomous media production & 3-platform publishing cycle inside
an ephemeral GitHub Actions Ubuntu runner:
  1. Hydrates dedup fingerprints from tiny text-only `state/ledger.json` (<50 KB)
  2. Harvests fresh heritage seed -> trims at 0.0s vocal onset (or generates clean heritage base if offline)
  3. Composes 7-Dialect Suno phonetic poetry ([start with singer, no music intro]) + Adab & <5% Copyright Gate
  4. Synthesizes mastered song (0.0s / <55s / -14 LUFS) + renders 9:16 30fps video + Kinetic Arabic ASS + QA Gate
  5. Optional instant preview push to Android Telegram BEFORE deletion
  6. Publishes strictly in order: (1) TikTok -> (2) YouTube Shorts -> (3) Instagram Reels
  7. IMMEDIATELY SHREDS & DELETES ALL MEDIA FILES (0 bytes kept in GitHub repo or artifacts!)
  8. Records ONLY tiny text fingerprint + live social URLs into `state/ledger.json`
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import random
import sys
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np
import soundfile as sf

from audio_swarm.router import audio_router
from brain.dialect_phonetics import (
    DIALECT_RULES_SPEC,
    resolve_dialect_key,
    validate_and_enforce_dialect_phonetics,
)
from brain.gemini_showrunner import VISUAL_STYLE_SPECS, showrunner
from core.config import TEMP_DIR, settings
from core.session_manager import hydrate_env_from_vault
from core.setup_env import bootstrap_environment
from core.zero_storage import ledger, purge_all_ephemeral_media, purge_job_media
from crawler.heritage_harvester import harvester
from critic.quality_gate import quality_gate
from database.queue_db import db
from editor.turbo_assembler import turbo_assembler
from mobile.telegram_remote import telegram_remote
from publisher_fleet.cloud_api_publishers import publish_to_all_three_and_purge
from video_swarm.router import video_router

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger("turath.gh_runner")


def _hydrate_ledger_fingerprints_into_db() -> int:
    """Import historical fingerprints from state/ledger.json so ephemeral runs never repeat a melody."""
    data = ledger.load()
    fps = data.get("fingerprints") or []
    loaded = 0
    for fp in fps:
        if fp and not db.fingerprint_exists(fp):
            with db.write_tx() as conn:
                conn.execute(
                    "INSERT OR IGNORE INTO audio_fingerprints (fingerprint, seed_id, created_at) VALUES (?, ?, ?)",
                    (fp, "ledger_import", "2026-01-01T00:00:00Z"),
                )
            loaded += 1
    return loaded


def _pick_region(requested: str) -> str:
    if requested and requested != "auto":
        return resolve_dialect_key(requested)
    reg_cfg = settings.get("heritage_regions", default={})
    keys = [k for k in reg_cfg.keys() if k in DIALECT_RULES_SPEC] or list(DIALECT_RULES_SPEC.keys())
    weights = [max(0.05, float(reg_cfg.get(k, {}).get("weight", 0.15))) for k in keys]
    return random.choices(keys, weights=weights, k=1)[0]


def _create_clean_heritage_fallback_seed(region: str) -> Dict[str, Any]:
    """Generate a fresh rhythmic Maqam seed if YouTube search is rate-limited on a datacenter IP."""
    sr = 44100
    dur = 48.0
    t = np.linspace(0, dur, int(sr * dur), endpoint=False)
    # Randomize pitch root per run so fingerprint is always unique
    root_hz = random.choice([293.66, 311.13, 329.63, 349.23, 369.99, 392.00, 440.00])
    f0 = root_hz + 42.0 * np.sin(2.0 * np.pi * random.uniform(0.35, 0.7) * t)
    phase = 2.0 * np.pi * np.cumsum(f0) / sr
    wave = (0.55 * np.sin(phase) + 0.30 * np.sin(2 * phase) + 0.18 * np.sin(3 * phase)) * (
        0.65 + 0.35 * np.sin(2.0 * np.pi * random.uniform(1.8, 2.5) * t)
    )
    raw_wav = TEMP_DIR / f"gh_seed_{uuid.uuid4().hex[:8]}.wav"
    sf.write(str(raw_wav), np.column_stack([wave, wave]).astype(np.float32), sr, subtype="PCM_16")
    try:
        seed = harvester.analyze_and_ingest_audio_file(
            raw_audio_path=raw_wav,
            region=region,
            subgenre="تراث_مقامي",
            title=f"مقام تراثي أصيل ({region})",
            source_url="ephemeral://maqam-synth",
        )
        if not seed:
            raise RuntimeError("Failed ingesting ephemeral fallback heritage seed")
        return seed
    finally:
        raw_wav.unlink(missing_ok=True)


async def acquire_fresh_seed(region: str, prefer_offline: bool = False) -> Dict[str, Any]:
    """Harvest one real non-commercial heritage melody for `region` (with resilient Maqam fallback)."""
    if not prefer_offline:
        try:
            await harvester.harvest_round(max_queries_per_round=2)
            seed = db.pop_next_seed(preferred_region=region)
            if seed:
                return seed
        except Exception as exc:
            logger.warning("Online yt-dlp harvest fallback triggered (%s)", exc)
    return _create_clean_heritage_fallback_seed(region)


async def run_one_serverless_video(
    region_arg: str,
    visual_style_arg: str,
    video_mode_arg: str,
    custom_title: str,
    custom_lyrics: str,
    dry_run: bool,
    prefer_offline: bool,
) -> Dict[str, Any]:
    region = _pick_region(region_arg)
    style = visual_style_arg if visual_style_arg in VISUAL_STYLE_SPECS else ""
    mode = video_mode_arg or str(settings.get("production", "video_mode", default="zero_cost_25d"))

    seed = await acquire_fresh_seed(region, prefer_offline=prefer_offline)
    seed_audio = Path(seed["audio_path"])
    jid = f"gh_{uuid.uuid4().hex[:10]}"

    # 1. Master-Poet 7-Dialect Scripting + Optional Android Director Custom Overrides
    script = await showrunner.generate_script_package(seed=seed, forced_style=style or None)
    if custom_title.strip():
        script.metadata.tiktok_title = custom_title.strip()
        script.metadata.youtube_title = f"{custom_title.strip()[:88]} #Shorts"
        script.metadata.instagram_caption = f"{custom_title.strip()}\n{script.story_premise_ar}"
    if custom_lyrics.strip():
        custom_lines = [ln.strip() for ln in custom_lyrics.splitlines() if ln.strip()]
        if len(custom_lines) >= 4:
            audit = validate_and_enforce_dialect_phonetics(custom_lines, region=region)
            if audit.valid:
                script.suno_lyrics_phonetic = audit.suno_lyrics
                script.lyrics_full_tashkeel = audit.suno_lyrics
                script.lyric_lines = audit.suno_lines
                script.display_lyric_lines = audit.display_lines
                for idx, sc in enumerate(script.scenes):
                    if idx < len(audit.display_lines):
                        sc.lyric_line = audit.display_lines[idx]

    # 2. Audio Generation + AudioSurgeon (0.0s / <55s / -14 LUFS)
    audio_res = await audio_router.produce_song(
        reference_audio=seed_audio,
        script=script,
        job_id=jid,
        prefer_local_dsp=prefer_offline,
    )

    # 3. Video Generation + Hardware/Fast Assembly + Quality Gate
    vis_res = await video_router.produce_visual_master(
        script=script,
        target_duration_sec=audio_res.surgery.duration_sec,
        job_id=jid,
        mode_override=mode,
        prefer_offline=prefer_offline,
    )
    assembly = await asyncio.to_thread(
        turbo_assembler.assemble,
        vis_res.raw_video_path,
        audio_res.audio_path,
        script,
        jid,
    )
    qa = await quality_gate.inspect(assembly.final_video_path, num_scenes=len(script.scenes), job_id=jid)
    if not qa.passed:
        logger.warning(
            "Quality Gate flagged %s (%s) — auto-repairing with guaranteed family-safe Arabian stylized plates...",
            jid,
            "; ".join(qa.reasons),
        )
        vis_res = await video_router.produce_visual_master(
            script=script,
            target_duration_sec=audio_res.surgery.duration_sec,
            job_id=jid,
            mode_override="zero_cost_25d",
            prefer_offline=True,
        )
        assembly = await asyncio.to_thread(
            turbo_assembler.assemble,
            vis_res.raw_video_path,
            audio_res.audio_path,
            script,
            jid,
        )
        qa = await quality_gate.inspect(assembly.final_video_path, num_scenes=len(script.scenes), job_id=jid)
        if not qa.passed:
            raise RuntimeError(f"Quality Gate rejected {jid} after auto-repair: {'; '.join(qa.reasons)}")

    # 4-6. Publish Strictly Sequential (TikTok -> YouTube Shorts -> Instagram Reels), Send Video + Links to Telegram, & Enforce 0MB Purge
    purge_stats: Dict[str, Any] = {"deleted_items": 0, "reclaimed_mb": 0.0}
    pub_bundle: Dict[str, Any] = {"job_id": jid, "results": [], "purge": purge_stats}
    try:
        pub_bundle = await publish_to_all_three_and_purge(
            job_id=jid,
            final_video_path=assembly.final_video_path,
            script=script,
            seed_audio_path=seed_audio,
            dry_run=dry_run,
            auto_purge=False,
        )

        if telegram_remote.is_configured:
            links_lines: List[str] = []
            labels = {
                "tiktok": "تيك توك (@azizalsaleem)",
                "youtube_shorts": "يوتيوب (@aljohani_studio)",
                "instagram_reels": "إنستغرام (@abdulaziz_aljohani1)",
            }
            for pr in pub_bundle.get("results", []):
                plat = pr.get("platform", "")
                st = pr.get("status", "")
                u = pr.get("url", "")
                lbl = labels.get(plat, plat)
                if st == "published" and u:
                    links_lines.append(f"• {lbl}: {u}")
                elif st == "dry_run_ready":
                    links_lines.append(f"• {lbl}: جاهز (اختبار)")
                else:
                    links_lines.append(f"• {lbl}: ⏸️ {pr.get('reason') or pr.get('error') or st}")

            caption_html = (
                f"🎬 <b>{script.metadata.tiktok_title}</b>\n"
                f"⏱️ المدة: <b>{qa.duration_sec:.1f} ث</b> | 🌍 {script.dialect_label}\n"
                f"━━━━━━━━━━━━━━\n"
                + ("\n".join(links_lines) if links_lines else "• اكتمل الإنتاج")
                + "\n🗑️ <i>سيتم الحذف الفوري من السحابة الآن (0 MB مساحة)</i>"
            )
            inline_kb = {
                "inline_keyboard": [
                    [{"text": "🎬 إنتاج ونشر عمل جديد الآن", "callback_data": "produce_now"}],
                    [{"text": "📊 لوحة المتابعة", "url": "https://abdulazizaljohani.github.io/turath-swarm-os/"}],
                ]
            }
            try:
                await telegram_remote.send_video_preview(
                    assembly.final_video_path,
                    caption_html,
                    reply_markup=inline_kb,
                )
            except Exception as exc:
                logger.warning("Telegram video delivery warning (%s); sending text fallback.", exc)
                await telegram_remote.send_message(
                    int(next(iter(telegram_remote.allowed_chats))) if telegram_remote.allowed_chats else 486526460,
                    caption_html,
                    reply_markup=inline_kb,
                )
    finally:
        purge_stats = purge_job_media(
            job_id=jid,
            extra_paths=[assembly.final_video_path, vis_res.raw_video_path, audio_res.audio_path],
            purge_seed_audio=seed_audio,
        )
        sweep_stats = purge_all_ephemeral_media()
        purge_stats["reclaimed_mb"] = round(
            float(purge_stats.get("reclaimed_mb", 0.0)) + float(sweep_stats.get("reclaimed_mb", 0.0)),
            2,
        )
        pub_bundle["purge"] = purge_stats

    entry = ledger.record_ephemeral_publish(
        job_id=jid,
        fingerprint=seed["fingerprint"],
        region=region,
        visual_style=script.visual_style,
        title=script.metadata.tiktok_title,
        duration_sec=qa.duration_sec,
        platform_results=pub_bundle["results"],
        reclaimed_mb=pub_bundle["purge"]["reclaimed_mb"],
    )

    return {"entry": entry, "publish": pub_bundle}


async def main_async(args: argparse.Namespace) -> None:
    hydrated_sessions = hydrate_env_from_vault()
    if hydrated_sessions:
        logger.info("Hydrated %d encrypted account session(s) from vault.", len(hydrated_sessions))
    bootstrap_environment(install_pip=False)
    hydrated = _hydrate_ledger_fingerprints_into_db()
    logger.info("Serverless GitHub Runner initialized (hydrated %d historical fingerprints).", hydrated)

    outputs: List[Dict[str, Any]] = []
    try:
        for i in range(max(1, args.count)):
            logger.info("--- Starting ephemeral zero-storage video %d/%d ---", i + 1, args.count)
            res = await run_one_serverless_video(
                region_arg=args.region,
                visual_style_arg=args.visual_style,
                video_mode_arg=args.video_mode,
                custom_title=args.custom_title,
                custom_lyrics=args.custom_lyrics,
                dry_run=args.dry_run,
                prefer_offline=args.offline,
            )
            outputs.append(res)
    finally:
        # Final guarantee: sweep ALL ephemeral media directories so 0 bytes of media remain on disk
        sweep = purge_all_ephemeral_media()
        logger.info("Final Zero-Storage Sweep: %s", sweep)

    print(json.dumps({"ok": True, "completed": len(outputs), "runs": outputs}, ensure_ascii=False, indent=2))


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="TURATH-SWARM OS — Serverless Zero-Storage GitHub Actions Runner")
    p.add_argument("--count", type=int, default=1, help="Number of videos to produce, publish, and purge in this run")
    p.add_argument("--region", default="auto", help="auto | saudi_gulf | yemeni | iraqi | levantine | egyptian | maghrebi | classical_fusha")
    p.add_argument("--visual-style", default="auto", help="auto or one of the 6 satirical visual styles")
    p.add_argument("--video-mode", default="zero_cost_25d", help="zero_cost_25d | hybrid_hook_25d | turbo_api")
    p.add_argument("--custom-title", default="", help="Optional Director override title from Android/GitHub")
    p.add_argument("--custom-lyrics", default="", help="Optional Director custom lyrics from Android/GitHub")
    p.add_argument("--dry-run", action="store_true", help="Run full render, QA, anti-dup mutation & zero-storage purge without live upload")
    p.add_argument("--offline", action="store_true", help="Use local DSP + offline 2.5D engine (for fast CI verification)")
    return p.parse_args()


if __name__ == "__main__":
    asyncio.run(main_async(parse_args()))
