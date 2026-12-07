"""
Asynchronous Producer-Consumer Swarm Orchestrator (core/swarm_orchestrator.py)
Coordinates 5-12 concurrent production workers backed by SQLite WAL Mode:
  - Automatic boot crash-recovery (power/internet outage resumption)
  - Daily quota pacing (1 to 300 videos/day) across weighted 5 heritage regions
  - Targeted single-scene Critic self-repair without stopping the production line
  - Integrated Background Heritage Harvester + Watchdog & Disk Cleaner
"""
from __future__ import annotations

import asyncio
import json
import logging
import random
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from audio_swarm.router import audio_router
from brain.gemini_showrunner import showrunner
from core.config import TEMP_DIR, settings
from core.self_healer import WatchdogAndCleaner
from crawler.heritage_harvester import harvester
from critic.quality_gate import quality_gate
from database.models import ScriptPackage
from database.queue_db import db
from editor.turbo_assembler import turbo_assembler
from publisher_fleet.matrix_dispatcher import fleet_dispatcher
from video_swarm.router import video_router

logger = logging.getLogger("turath.orchestrator")


class SwarmOrchestrator:
    """24/7 Autonomous Multi-Worker Producer-Consumer Swarm."""

    def __init__(self) -> None:
        self._running = False
        self._stop_event = asyncio.Event()
        self._tasks: Dict[str, asyncio.Task[Any]] = {}
        self._watchdog = WatchdogAndCleaner(restart_callback=self._restart_worker)

    @property
    def is_running(self) -> bool:
        return self._running

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._stop_event.clear()

        recovered = db.reset_in_flight_on_boot()
        if recovered:
            db.log_event("INFO", "orchestrator", f"Crash-recovered {recovered} in-flight jobs back to WAL queue.")

        settings.update({"system": {"autopilot_enabled": True}})

        from core.config import IS_ANDROID_TERMUX

        worker_count = max(1, min(12, int(settings.get("system", "concurrent_workers", default=8))))
        if IS_ANDROID_TERMUX:
            max_mobile = int(settings.get("mobile", "android_termux_max_workers", default=3))
            worker_count = min(worker_count, max(1, max_mobile))
            logger.info("Android Termux runtime detected — capping concurrent workers to %d for thermal safety.", worker_count)
        self._tasks["producer"] = asyncio.create_task(self._producer_loop(), name="producer")
        self._tasks["harvester"] = asyncio.create_task(harvester.run_forever(), name="harvester")
        self._tasks["watchdog"] = asyncio.create_task(self._watchdog.run_loop(), name="watchdog")

        for idx in range(1, worker_count + 1):
            wid = f"worker-{idx:02d}"
            self._tasks[wid] = asyncio.create_task(self._worker_loop(wid), name=wid)

        db.log_event("INFO", "orchestrator", f"FULL AUTOPILOT started with {worker_count} concurrent swarm workers.")
        logger.info("SwarmOrchestrator started (%d workers).", worker_count)

    async def stop(self) -> None:
        if not self._running:
            return
        self._running = False
        self._stop_event.set()
        harvester.stop()
        self._watchdog.stop()
        settings.update({"system": {"autopilot_enabled": False}})

        for name, task in list(self._tasks.items()):
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks.values(), return_exceptions=True)
        self._tasks.clear()

        for w in db.list_workers():
            db.upsert_heartbeat(w["worker_id"], w["role"], "stopped", current_job_id=None)

        db.log_event("INFO", "orchestrator", "Swarm Autopilot paused cleanly.")
        logger.info("SwarmOrchestrator stopped.")

    async def _restart_worker(self, worker_id: str) -> None:
        if not self._running:
            return
        old = self._tasks.get(worker_id)
        if old and not old.done():
            old.cancel()
        if worker_id.startswith("worker-"):
            self._tasks[worker_id] = asyncio.create_task(self._worker_loop(worker_id), name=worker_id)

    def _pick_weighted_region(self) -> str:
        reg_cfg = settings.get("heritage_regions", default={})
        regions = list(reg_cfg.keys()) or ["saudi_gulf"]
        weights = [max(0.01, float(reg_cfg[r].get("weight", 0.2))) for r in regions]
        return random.choices(regions, weights=weights, k=1)[0]

    async def _producer_loop(self) -> None:
        """Continuously feeds queued jobs up to the configured daily_target_videos (1-300)."""
        db.upsert_heartbeat("producer-01", "producer", "running")
        while not self._stop_event.is_set():
            try:
                target = int(settings.get("system", "daily_target_videos", default=150))
                counts = db.count_jobs_today()
                active_and_done = (
                    counts.get("queued", 0)
                    + counts.get("scripting", 0)
                    + counts.get("audio_gen", 0)
                    + counts.get("video_gen", 0)
                    + counts.get("assembling", 0)
                    + counts.get("critic_review", 0)
                    + counts.get("produced_today", 0)
                )
                queued_now = counts.get("queued", 0)
                workers = int(settings.get("system", "concurrent_workers", default=8))

                # Keep buffer healthy (up to 2x workers queued) without exceeding daily target
                if active_and_done < target and queued_now < workers * 2:
                    region = self._pick_weighted_region()
                    seed = db.pop_next_seed(preferred_region=region)
                    if seed:
                        style = showrunner.roulette.pick_next()
                        mode = str(settings.get("production", "video_mode", default="hybrid_hook_25d"))
                        jid = db.enqueue_job(
                            seed_id=seed["seed_id"],
                            region=seed["region"],
                            visual_style=style,
                            video_mode=mode,
                        )
                        logger.info("Producer enqueued %s [region=%s, style=%s, mode=%s]", jid, seed["region"], style, mode)
                db.upsert_heartbeat("producer-01", "producer", "running")
            except Exception as exc:
                logger.error("Producer loop error: %s", exc)
                db.upsert_heartbeat("producer-01", "producer", "error", last_error=str(exc))

            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=8.0)
            except asyncio.TimeoutError:
                pass

    async def _worker_loop(self, worker_id: str) -> None:
        """Consumer worker pulling jobs atomically from SQLite WAL queue."""
        db.upsert_heartbeat(worker_id, "consumer", "idle")
        while not self._stop_event.is_set():
            job = db.claim_next_job(worker_id, from_stages=("queued",))
            if not job:
                db.upsert_heartbeat(worker_id, "consumer", "idle", current_job_id=None)
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=4.0)
                except asyncio.TimeoutError:
                    pass
                continue

            jid = job["job_id"]
            try:
                await self.execute_single_job(job, worker_id=worker_id)
                db.upsert_heartbeat(worker_id, "consumer", "idle", current_job_id=None, increment_completed=True)
            except Exception as exc:
                logger.exception("Worker %s failed job %s: %s", worker_id, jid, exc)
                retry = int(job.get("retry_count", 0)) + 1
                next_stage = "queued" if retry < 3 else "failed"
                db.update_job(jid, stage=next_stage, worker_id=None, retry_count=retry, error_msg=str(exc))
                db.upsert_heartbeat(worker_id, "consumer", "error", current_job_id=None, last_error=str(exc))
                db.log_event("ERROR", worker_id, f"Job {jid} failed (attempt {retry}): {exc}")

    async def execute_single_job(
        self,
        job: Dict[str, Any],
        worker_id: str = "manual-runner",
        prefer_offline: bool = False,
        publish: bool = True,
    ) -> Dict[str, Any]:
        """Full autonomous pipeline for a single video job with Critic targeted scene repair."""
        jid = job["job_id"]
        seed = db.get_seed(job["seed_id"])
        if not seed:
            raise RuntimeError(f"Heritage seed {job['seed_id']} not found.")

        # 1. Scripting (Gemini Showrunner + Whisper <5% Copyright Guard + Adab Filter + 6-Style Roulette)
        db.upsert_heartbeat(worker_id, "consumer", "scripting", current_job_id=jid)
        db.update_job(jid, stage="scripting", worker_id=worker_id)
        script: ScriptPackage = await showrunner.generate_script_package(
            seed=seed,
            forced_style=job.get("visual_style") or None,
        )
        db.update_job(jid, visual_style=script.visual_style, script_json=script.model_dump_json())

        # 2. Audio Generation & Surgery (Suno v6 / Fast Engines + AudioSurgeon 0.0s / <55s / -14 LUFS)
        db.upsert_heartbeat(worker_id, "consumer", "audio_gen", current_job_id=jid)
        db.update_job(jid, stage="audio_gen")
        audio_res = await audio_router.produce_song(
            reference_audio=Path(seed["audio_path"]),
            script=script,
            job_id=jid,
            prefer_local_dsp=prefer_offline,
        )
        db.update_job(jid, audio_path=str(audio_res.audio_path))
        song_dur = audio_res.surgery.duration_sec

        # 3. Video Visual Generation (2.5D Comic / Hybrid Hook / Free Video Pool / Turbo API)
        db.upsert_heartbeat(worker_id, "consumer", "video_gen", current_job_id=jid)
        db.update_job(jid, stage="video_gen")
        video_res = await video_router.produce_visual_master(
            script=script,
            target_duration_sec=song_dur,
            job_id=jid,
            mode_override=job.get("video_mode") or None,
            prefer_offline=prefer_offline,
        )
        db.update_job(jid, raw_video_path=str(video_res.raw_video_path))

        # 4. Hardware-Accelerated Rhythmic Assembly (Forced-Aligned Kinetic Arabic ASS + -20dB SFX)
        db.upsert_heartbeat(worker_id, "consumer", "assembling", current_job_id=jid)
        db.update_job(jid, stage="assembling")
        assembly = await asyncio.to_thread(
            turbo_assembler.assemble,
            video_res.raw_video_path,
            audio_res.audio_path,
            script,
            jid,
        )
        db.update_job(jid, final_video_path=str(assembly.final_video_path))

        # 5. Critic Quality Gate + Automatic Targeted Scene Repair (max 2 repair loops)
        db.upsert_heartbeat(worker_id, "consumer", "critic_review", current_job_id=jid)
        db.update_job(jid, stage="critic_review")
        qa = await quality_gate.inspect(
            video_path=assembly.final_video_path,
            num_scenes=len(script.scenes),
            job_id=jid,
        )

        if not qa.passed and qa.failed_scenes:
            logger.warning("Critic requested targeted repair for scenes %s on %s", qa.failed_scenes, jid)
            db.update_job(jid, repair_scenes_json=json.dumps(qa.failed_scenes))
            repaired_vis = await video_router.produce_visual_master(
                script=script,
                target_duration_sec=song_dur,
                job_id=jid,
                mode_override="zero_cost_25d",
                prefer_offline=True,
                repair_scene_indices=qa.failed_scenes,
            )
            assembly = await asyncio.to_thread(
                turbo_assembler.assemble,
                repaired_vis.raw_video_path,
                audio_res.audio_path,
                script,
                jid,
            )
            qa = await quality_gate.inspect(
                video_path=assembly.final_video_path,
                num_scenes=len(script.scenes),
                job_id=jid,
            )

        db.update_job(jid, quality_report_json=qa.model_dump_json())
        if not qa.passed:
            raise RuntimeError(f"Quality Gate rejected {jid}: {'; '.join(qa.reasons)}")

        # 6. Autonomous Direct Publish + Optional Director Grace Window & Live Mobile Preview
        publish_results: List[Dict[str, Any]] = []
        grace_sec = max(0, int(settings.get("cloud", "publish_grace_window_sec", default=0)))

        # Push instant playable 9:16 preview card with Director Override buttons to Android Telegram
        try:
            from mobile.telegram_remote import telegram_remote

            if telegram_remote.is_configured and settings.get("cloud", "auto_send_telegram_director_cards", default=True):
                asyncio.create_task(
                    telegram_remote.send_director_video_card(
                        job_id=jid,
                        video_path=assembly.final_video_path,
                        script=script,
                        grace_sec=grace_sec if publish else 0,
                    )
                )
        except Exception:
            pass

        if publish:
            if grace_sec > 0:
                from datetime import datetime, timedelta, timezone

                deadline = datetime.now(timezone.utc) + timedelta(seconds=grace_sec)
                db.update_job(
                    jid,
                    stage="grace_window",
                    publish_grace_until=deadline.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    worker_id=None,
                )
                db.upsert_heartbeat(worker_id, "consumer", "grace_window", current_job_id=jid)
                elapsed = 0
                while elapsed < grace_sec and not self._stop_event.is_set():
                    await asyncio.sleep(2.0)
                    elapsed += 2
                    fresh = db.get_job(jid)
                    if not fresh:
                        break
                    if fresh.get("director_hold") or fresh["stage"] in ("held_by_director", "cancelled_by_director", "published"):
                        logger.info("Director intercepted %s during grace window (stage=%s).", jid, fresh["stage"])
                        publish = False
                        break

            fresh_now = db.get_job(jid) or {}
            if publish and not fresh_now.get("director_hold") and fresh_now.get("stage") not in ("cancelled_by_director", "published"):
                db.upsert_heartbeat(worker_id, "consumer", "publishing", current_job_id=jid)
                publish_results = await fleet_dispatcher.dispatch_job(
                    job_id=jid,
                    final_video_path=assembly.final_video_path,
                    script=script,
                    publish_immediately=True,
                )
        else:
            db.update_job(jid, stage="ready_to_publish", worker_id=None)

        return {
            "job_id": jid,
            "final_video_path": str(assembly.final_video_path),
            "duration_sec": assembly.duration_sec,
            "render_elapsed_sec": assembly.render_elapsed_sec,
            "encoder_used": assembly.encoder_used,
            "audio_engine": audio_res.engine_used,
            "video_mode": video_res.mode_used,
            "visual_style": script.visual_style,
            "quality_report": qa.model_dump(),
            "publish_results": publish_results,
        }


orchestrator = SwarmOrchestrator()
