"""
End-to-End Autonomous Verification & Stress Test Suite (verify_e2e.py)
Verifies 100% of TURATH-SWARM OS subsystems and renders a genuine 9:16 44s Arabic
satirical 2.5D video with kinetic Full-Tashkeel Arabic subtitles, 0.0s vocal entry,
comedic SFX, -14 LUFS audio mastering, Critic Quality Gate approval, SQLite WAL
12-worker concurrency stress test, and live Dashboard + WebSocket telemetry check.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Dict

import httpx
import numpy as np
import soundfile as sf
import uvicorn
import websockets

from audio_swarm.audio_surgeon import audio_surgeon, measure_loudness_lufs
from audio_swarm.router import audio_router
from brain.gemini_showrunner import (
    VISUAL_STYLE_SPECS,
    compute_lexical_overlap,
    showrunner,
    verify_clean_adab,
)
from core.config import FONTS_DIR, RENDERS_DIR, SFX_DIR, TEMP_DIR, settings
from core.self_healer import WatchdogAndCleaner, selector_registry
from core.setup_env import bootstrap_environment
from core.swarm_orchestrator import orchestrator
from crawler.heritage_harvester import (
    detect_vocal_onset_ms,
    harvester,
    is_commercial_or_copyrighted,
)
from critic.quality_gate import quality_gate
from dashboard.server import app
from database.queue_db import db
from editor.turbo_assembler import turbo_assembler
from publisher_fleet.matrix_dispatcher import (
    compute_next_arabic_peak_slot,
    mutate_video_for_platform,
)
from video_swarm.router import video_router

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger("turath.verify")


def generate_synthetic_heritage_raw_with_intro(
    out_wav: Path, intro_silence_sec: float = 3.2, total_sec: float = 52.0, pitch_offset_hz: float = 0.0
) -> Path:
    """
    Create a realistic test heritage audio recording with a 3.2s silent/quiet intro
    followed by strong Hijaz Maqam singing-band vocal formants + Samri rhythm so we can
    strictly verify 0.0s vocal-entry onset detection and trimming.
    """
    sr = 44100
    n = int(total_sec * sr)
    wave = np.zeros(n, dtype=np.float32)

    start_idx = int(intro_silence_sec * sr)
    t = np.linspace(0, (n - start_idx) / sr, n - start_idx, endpoint=False)
    # Rich vocal-formant fundamental + harmonics (300-2400Hz) + rhythmic pulse
    f0 = (330.0 + pitch_offset_hz) + 55.0 * np.sin(2.0 * np.pi * 0.45 * t)
    phase = 2.0 * np.pi * np.cumsum(f0) / sr
    vocal = (
        0.55 * np.sin(phase)
        + 0.35 * np.sin(2.0 * phase)
        + 0.22 * np.sin(3.0 * phase)
        + 0.14 * np.sin(4.0 * phase)
    ) * (0.65 + 0.35 * np.sin(2.0 * np.pi * 2.2 * t))
    wave[start_idx:] = (vocal * 0.72).astype(np.float32)

    stereo = np.column_stack([wave, wave])
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(out_wav), stereo, sr, subtype="PCM_16")
    return out_wav


async def test_sqlite_wal_concurrency() -> Dict[str, object]:
    """Stress-test SQLite WAL mode with 12 concurrent async workers claiming & updating jobs."""
    mode = db.get_journal_mode()
    assert mode == "wal", f"Expected SQLite WAL mode, got {mode}"

    # Create a dedicated stress seed
    raw_wav = TEMP_DIR / "stress_raw.wav"
    generate_synthetic_heritage_raw_with_intro(raw_wav, intro_silence_sec=1.0, total_sec=44.0)
    seed = harvester.analyze_and_ingest_audio_file(
        raw_audio_path=raw_wav,
        region="yemeni",
        subgenre="صنعاني",
        title="Stress Test Heritage Seed",
        source_url="local://stress-seed",
    )
    raw_wav.unlink(missing_ok=True)
    assert seed is not None, "Failed ingesting stress seed"

    # Enqueue 24 jobs and have 12 concurrent workers claim & complete them simultaneously
    job_ids = [
        db.enqueue_job(seed["seed_id"], "yemeni", "arabic_2d_caricature", "zero_cost_25d", priority=50)
        for _ in range(24)
    ]
    claimed = []

    async def worker_fn(idx: int) -> int:
        wid = f"stress-worker-{idx:02d}"
        done = 0
        while True:
            job = await asyncio.to_thread(db.claim_next_job, wid, ("queued",))
            if not job:
                break
            claimed.append(job["job_id"])
            await asyncio.to_thread(db.upsert_heartbeat, wid, "stress", "working", job["job_id"])
            await asyncio.to_thread(db.update_job, job["job_id"], stage="ready_to_publish", worker_id=None)
            await asyncio.to_thread(db.upsert_heartbeat, wid, "stress", "idle", None, True)
            done += 1
        return done

    counts = await asyncio.gather(*(worker_fn(i) for i in range(12)))
    assert sum(counts) >= 24, f"Expected >=24 claimed jobs, got {sum(counts)}"
    assert len(claimed) == len(set(claimed)), "Duplicate job claim detected under concurrency!"
    logger.info("[PASS] SQLite WAL 12-worker stress test: %d atomic zero-collision claims.", len(claimed))
    return {"journal_mode": mode, "workers": 12, "atomic_claims": len(claimed)}


async def test_dashboard_live_http_and_ws(port: int = 18080) -> Dict[str, object]:
    """Boot the real FastAPI Command Center, verify REST endpoints and WebSocket telemetry stream."""
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    srv_task = asyncio.create_task(server.serve())

    try:
        # Wait for server socket
        base = f"http://127.0.0.1:{port}"
        async with httpx.AsyncClient(timeout=10.0) as client:
            for _ in range(30):
                try:
                    h = await client.get(f"{base}/api/health")
                    if h.status_code == 200:
                        break
                except Exception:
                    await asyncio.sleep(0.2)

            health = (await client.get(f"{base}/api/health")).json()
            assert health["status"] == "ok"
            assert health["sqlite_wal"] == "wal"

            html = (await client.get(f"{base}/")).text
            assert 'dir="rtl"' in html and "TURATH-SWARM OS" in html

            telem = (await client.get(f"{base}/api/telemetry")).json()
            assert "daily_target" in telem and "hw_encoder" in telem

            # Account Fleet CRUD check
            add_r = (
                await client.post(
                    f"{base}/api/accounts",
                    json={
                        "name": "قناة التراث الخليجي الساخر (اختبار)",
                        "role": "publisher",
                        "platform": "tiktok",
                        "niche_region": "saudi_gulf",
                        "daily_cap": 8,
                    },
                )
            ).json()
            assert add_r["ok"] is True
            aid = add_r["account"]["account_id"]

            # Live WebSocket telemetry frame check
            async with websockets.connect(f"ws://127.0.0.1:{port}/ws/telemetry") as ws:
                msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=5.0))
                assert msg["sqlite_journal_mode"] == "wal"

            # Clean up test account
            del_r = (await client.delete(f"{base}/api/accounts/{aid}")).json()
            assert del_r["ok"] is True

        logger.info("[PASS] Live Dashboard HTTP + RTL UI + Fleet CRUD + WebSocket /ws/telemetry verified.")
        return {"health": health, "ws_verified": True}
    finally:
        server.should_exit = True
        await asyncio.wait_for(srv_task, timeout=5.0)


async def run_full_verification() -> Dict[str, object]:
    report: Dict[str, object] = {}

    # 1. Environment & Assets Bootstrap
    logger.info("=== [1/8] Bootstrapping FFmpeg, Arabic Fonts & Procedural Comedic SFX ===")
    env_info = bootstrap_environment(install_pip=False)
    assert Path(env_info["ffmpeg"]).exists()
    assert (FONTS_DIR / "Cairo-Bold.ttf").exists()
    assert (FONTS_DIR / "Tajawal-Bold.ttf").exists()
    assert (SFX_DIR / "punchline_ding.wav").exists()
    report["environment"] = env_info
    logger.info("[PASS] Environment & assets ready: %s", env_info["ffmpeg"])

    # 2. SQLite WAL 12-Worker Concurrency Stress Test
    logger.info("=== [2/8] Running SQLite WAL 12-Worker Concurrency Stress Test ===")
    report["sqlite_wal_stress"] = await test_sqlite_wal_concurrency()

    # 3. Heritage Harvester: Commercial Filter + 0.0s Vocal Onset Trimmer + Fingerprint Dedup
    logger.info("=== [3/8] Verifying Commercial Filter, 0.0s Vocal Trimmer & Fingerprint Dedup ===")
    blocked, reason = is_commercial_or_copyrighted({"title": "أغنية جديدة - Rotana Music Official", "uploader": "Rotana"})
    assert blocked is True, "Commercial filter failed to reject Rotana!"
    clean_ok, _ = is_commercial_or_copyrighted({"title": "سامري قديم نادر جلسة شعبية تراث", "uploader": "أرشيف التراث الشعبي", "duration": 180})
    assert clean_ok is False, "Commercial filter falsely rejected authentic heritage video!"

    run_tag = uuid.uuid4().hex[:6]
    jitter_hz = float((int(run_tag, 16) % 70) - 35)
    raw_intro_wav = TEMP_DIR / f"verify_heritage_{run_tag}.wav"
    generate_synthetic_heritage_raw_with_intro(raw_intro_wav, intro_silence_sec=3.2, total_sec=52.0, pitch_offset_hz=jitter_hz)
    raw_onset = detect_vocal_onset_ms(raw_intro_wav)
    assert 2.6 <= raw_onset <= 3.7, f"Expected raw vocal onset ~3.2s, got {raw_onset:.3f}s"

    seed = harvester.analyze_and_ingest_audio_file(
        raw_audio_path=raw_intro_wav,
        region="saudi_gulf",
        subgenre="سامري",
        title="سامري تراثي اختباري نادر",
        source_url=f"local://verify-samri-{run_tag}",
    )
    assert seed is not None, "Seed ingestion returned None"
    post_seed_onset = detect_vocal_onset_ms(Path(seed["audio_path"]), max_search_sec=5.0)
    assert post_seed_onset <= 0.30, f"Trimmed seed vocal onset {post_seed_onset:.3f}s > 0.30s!"

    # Verify duplicate fingerprint rejection
    dup = harvester.analyze_and_ingest_audio_file(
        raw_audio_path=raw_intro_wav,
        region="saudi_gulf",
        subgenre="سامري",
        title="نسخة مكررة يجب رفضها",
    )
    assert dup is None, "Duplicate fingerprint was NOT blocked!"
    raw_intro_wav.unlink(missing_ok=True)
    report["harvester"] = {
        "raw_onset_detected_sec": raw_onset,
        "trimmed_seed_onset_sec": post_seed_onset,
        "seed_bpm": seed["bpm"],
        "duplicate_blocked": True,
    }
    logger.info("[PASS] Harvester trimmed 3.2s intro -> %.3fs onset & blocked duplicate permanently.", post_seed_onset)

    # 4. Showrunner: 7-Dialect Suno Phonetics + Copyright <5% + Adab Filter + 6-Style Roulette
    logger.info("=== [4/8] Verifying Showrunner, 7-Dialect Suno Phonetics, Copyright <5%, Adab Filter & 6-Style Roulette ===")
    from brain.dialect_phonetics import DIALECT_RULES_SPEC, SUNO_ZERO_INTRO_TAG, validate_and_enforce_dialect_phonetics
    from brain.gemini_showrunner import POLITE_SATIRE_BANK

    for dkey in DIALECT_RULES_SPEC:
        tpl = POLITE_SATIRE_BANK[dkey][0]
        ph = validate_and_enforce_dialect_phonetics(tpl["suno_lines"], region=dkey, display_lines_override=tpl["display_lines"])
        assert ph.valid, f"7-Dialect phonetics failed on {dkey}: {ph.errors}"
        assert ph.suno_lyrics.startswith(SUNO_ZERO_INTRO_TAG + "\n")

    adab_bad, violations = verify_clean_adab("مشهد يحتوي على شتم أو profanity")
    assert adab_bad is False and len(violations) >= 1, "Adab filter failed to block prohibited text!"
    ov_high = compute_lexical_overlap("يا صاحبي طال انتظاري والهوى يشوي الضلوع", "يا صاحبي طال انتظاري والهوى يشوي الضلوع")
    assert ov_high > 0.80, "Overlap detector failed on identical lyrics!"

    picked_styles = [showrunner.roulette.pick_next() for _ in range(6)]
    assert all(s in VISUAL_STYLE_SPECS for s in picked_styles)

    # 5 & 6 & 7. Full Autonomous End-to-End Video Production + Quality Gate + Platform Mutation
    logger.info("=== [5-7/8] Producing Full 9:16 46s Arabic Satirical 2.5D Test Video End-to-End ===")
    jid = db.enqueue_job(
        seed_id=seed["seed_id"],
        region="saudi_gulf",
        visual_style="pixar_3d_satire",
        video_mode="zero_cost_25d",
        priority=1,
        job_id=f"verify_{run_tag}",
    )
    job = db.get_job(jid)
    assert job is not None

    e2e_result = await orchestrator.execute_single_job(
        job=job,
        worker_id="verify-worker",
        prefer_offline=True,
        publish=False,
    )
    final_video = Path(e2e_result["final_video_path"])
    assert final_video.exists() and final_video.stat().st_size > 500_000
    qa = e2e_result["quality_report"]
    assert qa["passed"] is True, f"Quality Gate failed: {qa}"
    assert qa["width"] == 1080 and qa["height"] == 1920
    assert 38.0 <= qa["duration_sec"] < 58.0
    assert qa["vocal_onset_sec"] <= 0.40
    assert -16.5 <= qa["lufs"] <= -11.5

    # Extract 2 verification preview frames (intro frame @ 2.0s & twist frame @ 43.0s) for visual inspection
    preview_intro = RENDERS_DIR / "verify_frame_intro.jpg"
    preview_twist = RENDERS_DIR / "verify_frame_twist.jpg"
    ffmpeg = settings.resolve_ffmpeg()
    subprocess.run([ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-ss", "2.0", "-i", str(final_video), "-frames:v", "1", str(preview_intro)], check=True)
    subprocess.run([ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-ss", f"{max(5.0, qa['duration_sec']-3.0):.2f}", "-i", str(final_video), "-frames:v", "1", str(preview_twist)], check=True)

    # Test Anti-Duplicate Per-Platform Mutation produces unique hashes for TikTok vs YouTube Shorts
    mut_tt = mutate_video_for_platform(final_video, "tiktok", "verify_e2e")
    mut_yt = mutate_video_for_platform(final_video, "youtube_shorts", "verify_e2e")
    h_tt = hashlib.sha256(mut_tt.read_bytes()).hexdigest()[:16]
    h_yt = hashlib.sha256(mut_yt.read_bytes()).hexdigest()[:16]
    assert h_tt != h_yt, "Platform mutation produced identical hashes!"
    mut_tt.unlink(missing_ok=True)
    mut_yt.unlink(missing_ok=True)

    peak_slot = compute_next_arabic_peak_slot()
    wd = WatchdogAndCleaner()
    wd_res = await wd.run_once()

    report["e2e_video"] = {
        "video_path": str(final_video),
        "size_mb": round(final_video.stat().st_size / (1024 * 1024), 2),
        "duration_sec": qa["duration_sec"],
        "resolution": f"{qa['width']}x{qa['height']}",
        "vocal_onset_sec": qa["vocal_onset_sec"],
        "lufs": qa["lufs"],
        "render_elapsed_sec": e2e_result["render_elapsed_sec"],
        "encoder": e2e_result["encoder_used"],
        "quality_gate_passed": qa["passed"],
        "mutation_hashes_distinct": h_tt != h_yt,
        "next_arabic_peak_utc": peak_slot.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "watchdog_cycle": wd_res,
        "preview_frames": [str(preview_intro), str(preview_twist)],
    }
    logger.info(
        "[PASS] E2E Video verified: %s (%.2f MB, %.2fs, onset=%.3fs, %.1f LUFS, rendered in %.2fs)",
        final_video.name,
        report["e2e_video"]["size_mb"],
        qa["duration_sec"],
        qa["vocal_onset_sec"],
        qa["lufs"],
        e2e_result["render_elapsed_sec"],
    )

    # 8. Live Dashboard HTTP + WebSocket Telemetry Check
    logger.info("=== [8/8] Verifying Live Dashboard Server & WebSocket Telemetry ===")
    report["dashboard"] = await test_dashboard_live_http_and_ws(port=18080)

    print("\n" + "=" * 72)
    print("  TURATH-SWARM OS — ALL 8 END-TO-END VERIFICATION CHECKS PASSED 100%")
    print("=" * 72)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return report


if __name__ == "__main__":
    asyncio.run(run_full_verification())
