"""
Director's Freedom & Surgical Mobile Editing Engine (core/director_studio.py)
Gives the creator 100% live creative control from their Android phone while the Cloud Swarm
runs fully autonomously 24/7:
  - Watch any produced video in vertical 9:16 mobile feed with live publish countdown
  - Hold / Resume publishing on any single video without pausing the swarm
  - Edit Suno phonetic lyrics (auto-validated by 7-dialect phonetics engine), on-screen Arabic
    subtitles, individual scene prompts/expressions/camera motions/comedy FX/SFX cues, visual style,
    and per-platform TikTok/YouTube/Instagram titles & hashtags
  - 3 Surgical Re-Render Speed Tiers:
      1) subtitles_only  (~10s) — re-burns edited Arabic subtitles & SFX onto existing video/audio
      2) scenes_only     (~15s) — regenerates ONLY the modified scenes + re-stitches + re-burns
      3) full_remix             — regenerates song audio + visuals + subtitles + QA gate
  - Force Immediate Publish to TikTok -> YouTube Shorts -> Instagram Reels OR Cancel/Archive
"""
from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from audio_swarm.router import audio_router
from brain.dialect_phonetics import (
    DIALECT_RULES_SPEC,
    resolve_dialect_key,
    validate_and_enforce_dialect_phonetics,
)
from brain.gemini_showrunner import VISUAL_STYLE_SPECS, verify_clean_adab
from core.config import settings
from critic.quality_gate import quality_gate
from database.models import ScriptPackage
from database.queue_db import db
from editor.turbo_assembler import turbo_assembler
from publisher_fleet.matrix_dispatcher import fleet_dispatcher
from video_swarm.router import video_router

logger = logging.getLogger("turath.director")


class DirectorStudio:
    """Live Mobile Director Editing, Hold/Override, and Surgical Re-Render Engine."""

    def list_studio_feed(self, limit: int = 24) -> List[Dict[str, Any]]:
        """Return mobile-ready vertical 9:16 studio feed cards with live grace countdown & publish links."""
        jobs = db.list_jobs(limit=limit)
        pub_records = db.list_publish_records(limit=120)
        pubs_by_job: Dict[str, List[Dict[str, Any]]] = {}
        for pr in pub_records:
            pubs_by_job.setdefault(pr["job_id"], []).append(
                {
                    "platform": pr["platform"],
                    "status": pr["status"],
                    "url": pr.get("published_url") or "",
                    "account_name": pr.get("account_name") or pr["account_id"],
                }
            )

        now_ts = datetime.now(timezone.utc).timestamp()
        feed: List[Dict[str, Any]] = []
        for j in jobs:
            vp = j.get("final_video_path")
            if not vp or not Path(vp).exists():
                continue
            script_summary: Dict[str, Any] = {}
            if j.get("script_json"):
                try:
                    sj = json.loads(j["script_json"])
                    script_summary = {
                        "title": sj.get("metadata", {}).get("tiktok_title", "") or j["job_id"],
                        "premise": sj.get("story_premise_ar", ""),
                        "dialect_label": sj.get("dialect_label", j["region"]),
                        "style_label_ar": sj.get("visual_style_label_ar", j["visual_style"]),
                        "scene_count": len(sj.get("scenes", [])),
                    }
                except Exception:
                    pass

            qa_summary: Dict[str, Any] = {}
            if j.get("quality_report_json"):
                try:
                    qr = json.loads(j["quality_report_json"])
                    qa_summary = {
                        "passed": qr.get("passed", True),
                        "duration_sec": qr.get("duration_sec", 0.0),
                        "lufs": qr.get("lufs", -14.0),
                        "vocal_onset_sec": qr.get("vocal_onset_sec", 0.0),
                    }
                except Exception:
                    pass

            grace_remaining = 0
            grace_iso = j.get("publish_grace_until")
            if j["stage"] == "grace_window" and grace_iso and not j.get("director_hold"):
                try:
                    target_ts = datetime.strptime(grace_iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
                    grace_remaining = max(0, int(round(target_ts - now_ts)))
                except Exception:
                    grace_remaining = 0

            feed.append(
                {
                    "job_id": j["job_id"],
                    "stage": j["stage"],
                    "region": j["region"],
                    "visual_style": j["visual_style"],
                    "video_mode": j["video_mode"],
                    "director_hold": bool(j.get("director_hold")),
                    "director_edited": bool(j.get("director_edited")),
                    "grace_remaining_sec": grace_remaining,
                    "video_url": f"/media/renders/{Path(vp).name}",
                    "cost_usd": float(j.get("cost_usd") or 0.0),
                    "updated_at": j.get("updated_at"),
                    "script_summary": script_summary,
                    "qa": qa_summary,
                    "publications": pubs_by_job.get(j["job_id"], []),
                }
            )
        return feed

    def get_job_blueprint(self, job_id: str) -> Dict[str, Any]:
        """Load the complete editable Director Blueprint for a single video job."""
        job = db.get_job(job_id)
        if not job:
            raise KeyError(f"Job {job_id} not found")
        if not job.get("script_json"):
            raise ValueError(f"Job {job_id} does not have a generated script yet")

        script = ScriptPackage.model_validate_json(job["script_json"])
        vp = job.get("final_video_path")
        return {
            "job_id": job_id,
            "stage": job["stage"],
            "region": job["region"],
            "visual_style": script.visual_style,
            "video_mode": job["video_mode"],
            "director_hold": bool(job.get("director_hold")),
            "director_edited": bool(job.get("director_edited")),
            "video_url": f"/media/renders/{Path(vp).name}" if (vp and Path(vp).exists()) else "",
            "script": script.model_dump(),
        }

    async def apply_edits_and_rerender(
        self,
        job_id: str,
        edits: Dict[str, Any],
        rerender_tier: str = "subtitles_only",
        auto_publish_after: bool = False,
        prefer_offline: bool = False,
    ) -> Dict[str, Any]:
        """
        Apply Director edits from Android phone and run surgical re-render:
          - subtitles_only : instant subtitle/caption/SFX re-burn (~10s)
          - scenes_only    : regenerate ONLY edited scenes + re-stitch + re-burn (~15s)
          - full_remix     : regenerate song audio + visuals + subtitles + QA
        """
        job = db.get_job(job_id)
        if not job or not job.get("script_json"):
            raise KeyError(f"Job {job_id} not ready for editing")

        script = ScriptPackage.model_validate_json(job["script_json"])
        dkey = resolve_dialect_key(edits.get("region") or script.region)

        # Pause autonomous publish while Director is editing
        db.set_director_hold(job_id, True)
        db.update_job(job_id, stage="assembling", director_edited=1)

        edited_scene_indices: List[int] = []

        # 1. Visual Style override
        new_style = edits.get("visual_style")
        if new_style and new_style in VISUAL_STYLE_SPECS and new_style != script.visual_style:
            script.visual_style = new_style
            script.visual_style_label_ar = VISUAL_STYLE_SPECS[new_style]["label_ar"]
            edited_scene_indices = [sc.scene_index for sc in script.scenes]

        # 2. Suno Phonetic Lyrics & Display Subtitle Lyrics
        suno_lines_in = edits.get("suno_lyric_lines")
        disp_lines_in = edits.get("display_lyric_lines")
        if suno_lines_in is not None or disp_lines_in is not None:
            raw_suno = [str(x).strip() for x in (suno_lines_in if suno_lines_in is not None else script.lyric_lines) if str(x).strip()]
            raw_disp = [str(x).strip() for x in (disp_lines_in if disp_lines_in is not None else script.display_lyric_lines) if str(x).strip()]
            phon_audit = validate_and_enforce_dialect_phonetics(
                raw_suno,
                region=dkey,
                display_lines_override=raw_disp if len(raw_disp) == len(raw_suno) else None,
            )
            if not phon_audit.valid:
                db.set_director_hold(job_id, True)
                raise ValueError("مخالفة قواعد النطق الشعري لـ Suno: " + " | ".join(phon_audit.errors))
            script.suno_lyrics_phonetic = phon_audit.suno_lyrics
            script.lyrics_full_tashkeel = phon_audit.suno_lyrics
            script.lyric_lines = phon_audit.suno_lines
            script.display_lyric_lines = phon_audit.display_lines
            script.phonetics_verified = phon_audit.valid
            script.diacritic_density = phon_audit.diacritic_density
            for idx, sc in enumerate(script.scenes):
                if idx < len(script.display_lyric_lines):
                    sc.lyric_line = script.display_lyric_lines[idx]

        # 3. Per-scene directive overrides (prompt, expression, camera motion, comedy FX, SFX, lyric_line)
        scene_patches = edits.get("scenes")
        if isinstance(scene_patches, list):
            for patch in scene_patches:
                idx = int(patch.get("scene_index", -1))
                if 0 <= idx < len(script.scenes):
                    sc = script.scenes[idx]
                    visual_changed = False
                    for v_field in ("visual_prompt", "character_expression", "camera_motion", "comedy_fx"):
                        if v_field in patch and patch[v_field] != getattr(sc, v_field):
                            setattr(sc, v_field, str(patch[v_field]))
                            visual_changed = True
                    if "sfx_cue" in patch:
                        sc.sfx_cue = str(patch["sfx_cue"])
                    if "lyric_line" in patch and str(patch["lyric_line"]).strip():
                        sc.lyric_line = str(patch["lyric_line"]).strip()
                        if idx < len(script.display_lyric_lines):
                            script.display_lyric_lines[idx] = sc.lyric_line
                    if visual_changed:
                        edited_scene_indices.append(idx)

        # 4. Per-platform Metadata overrides (TikTok / YouTube Shorts / Instagram Reels)
        meta_patch = edits.get("metadata")
        if isinstance(meta_patch, dict):
            for field in (
                "tiktok_title", "tiktok_hashtags",
                "youtube_title", "youtube_description", "youtube_hashtags",
                "instagram_caption", "instagram_hashtags",
            ):
                if field in meta_patch:
                    setattr(script.metadata, field, meta_patch[field])

        # Enforce 100% Clean & Polite Viral Satire Invariant on Director edits too!
        adab_bundle = " ".join(
            [
                "\n".join(script.display_lyric_lines or script.lyric_lines),
                script.metadata.tiktok_title,
                script.metadata.youtube_title,
                script.metadata.instagram_caption,
                " ".join(s.visual_prompt for s in script.scenes),
            ]
        )
        adab_ok, violations = verify_clean_adab(adab_bundle)
        if not adab_ok:
            raise ValueError(f"تعديل مرفوض لمخالفة معيار الأدب النظيف 100%: {', '.join(violations)}")

        # Persist updated Director script into SQLite WAL
        db.update_job(job_id, region=dkey, visual_style=script.visual_style, script_json=script.model_dump_json())

        audio_path = Path(job["audio_path"]) if job.get("audio_path") else None
        raw_video_path = Path(job["raw_video_path"]) if job.get("raw_video_path") else None
        seed = db.get_seed(job["seed_id"])

        # Execute Surgical Re-Render Tier
        if rerender_tier == "full_remix":
            if not seed:
                raise RuntimeError("Original heritage seed unavailable for full audio remix.")
            audio_res = await audio_router.produce_song(
                reference_audio=Path(seed["audio_path"]),
                script=script,
                job_id=job_id,
                prefer_local_dsp=prefer_offline,
            )
            audio_path = audio_res.audio_path
            db.update_job(job_id, audio_path=str(audio_path))
            vis_res = await video_router.produce_visual_master(
                script=script,
                target_duration_sec=audio_res.surgery.duration_sec,
                job_id=job_id,
                mode_override=edits.get("video_mode") or job.get("video_mode"),
                prefer_offline=prefer_offline,
            )
            raw_video_path = vis_res.raw_video_path
            db.update_job(job_id, raw_video_path=str(raw_video_path))
        elif rerender_tier == "scenes_only":
            if not audio_path or not audio_path.exists():
                raise RuntimeError("Audio track missing; run full_remix instead.")
            from audio_swarm.audio_surgeon import probe_audio_duration

            dur = probe_audio_duration(audio_path)
            target_scenes = sorted(set(edited_scene_indices)) if edited_scene_indices else None
            vis_res = await video_router.produce_visual_master(
                script=script,
                target_duration_sec=dur,
                job_id=job_id,
                mode_override=edits.get("video_mode") or "zero_cost_25d",
                prefer_offline=prefer_offline,
                repair_scene_indices=target_scenes,
            )
            raw_video_path = vis_res.raw_video_path
            db.update_job(job_id, raw_video_path=str(raw_video_path))
        else:
            # subtitles_only (blazing fast ~10s re-burn!)
            if not audio_path or not audio_path.exists() or not raw_video_path or not raw_video_path.exists():
                raise RuntimeError("Missing audio or visual master for subtitles_only re-render.")

        assembly = await asyncio.to_thread(
            turbo_assembler.assemble,
            raw_video_path,
            audio_path,
            script,
            job_id,
        )
        qa = await quality_gate.inspect(assembly.final_video_path, num_scenes=len(script.scenes), job_id=job_id)
        db.update_job(
            job_id,
            final_video_path=str(assembly.final_video_path),
            quality_report_json=qa.model_dump_json(),
            stage="ready_to_publish" if auto_publish_after else "held_by_director",
            director_hold=0 if auto_publish_after else 1,
            director_edited=1,
        )

        db.log_event(
            "INFO",
            "director_studio",
            f"Director edited & re-rendered {job_id} ({rerender_tier}) in {assembly.render_elapsed_sec:.2f}s — QA passed={qa.passed}",
            {"job_id": job_id, "tier": rerender_tier, "edited_scenes": edited_scene_indices},
        )

        pub_results: List[Dict[str, Any]] = []
        if auto_publish_after and qa.passed:
            pub_results = await fleet_dispatcher.dispatch_job(
                job_id=job_id,
                final_video_path=assembly.final_video_path,
                script=script,
                publish_immediately=True,
            )

        return {
            "ok": True,
            "job_id": job_id,
            "rerender_tier": rerender_tier,
            "render_elapsed_sec": assembly.render_elapsed_sec,
            "video_url": f"/media/renders/{assembly.final_video_path.name}",
            "qa": qa.model_dump(),
            "publish_results": pub_results,
        }

    async def publish_now(self, job_id: str) -> Dict[str, Any]:
        """Immediately release any Director Hold and publish to TikTok -> YouTube Shorts -> Instagram Reels."""
        job = db.get_job(job_id)
        if not job or not job.get("final_video_path") or not job.get("script_json"):
            raise KeyError(f"Job {job_id} has no rendered video ready to publish.")
        db.set_director_hold(job_id, False)
        script = ScriptPackage.model_validate_json(job["script_json"])
        results = await fleet_dispatcher.dispatch_job(
            job_id=job_id,
            final_video_path=Path(job["final_video_path"]),
            script=script,
            publish_immediately=True,
        )
        return {"ok": True, "job_id": job_id, "publish_results": results}

    def cancel_job(self, job_id: str) -> Dict[str, Any]:
        """Cancel and prevent a video from ever being published."""
        db.update_job(job_id, stage="cancelled_by_director", director_hold=1, worker_id=None)
        db.log_event("INFO", "director_studio", f"Director cancelled job {job_id}.")
        return {"ok": True, "job_id": job_id, "stage": "cancelled_by_director"}


director_studio = DirectorStudio()
