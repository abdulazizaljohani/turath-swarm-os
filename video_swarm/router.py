"""
Module 4: Satirical Video Swarm Router (video_swarm/router.py)
Smartly routes video production across 4 parallel tiers based on mode, quota & cost:
  1. zero_cost_25d     — Pure 2.5D Comic Animation Engine ($0, 200+ videos/day)
  2. hybrid_hook_25d   — Hybrid Viral Hook Strategy: full-motion clip (Flow/Qwen/ImagineArt/Meta/LTX)
                         for the first 5s visual hook + 2.5D Comic Engine for remaining ~41s (saves 75% credits!)
  3. full_ai_video     — Full-motion clips from Free Video Pool stitched to beats ($0 extra)
  4. turbo_api         — Ultra-cheap fal.ai LTX-2 19B / H3 Max Turbo full-motion (~$0.08/video)
Stitches clips into a seamless 1080x1920 30fps silent visual master with whip-pan transitions.
"""
from __future__ import annotations

import asyncio
import logging
import subprocess
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Sequence

from core.config import CLIPS_DIR, TEMP_DIR, settings
from database.models import ScriptPackage
from database.queue_db import db
from video_swarm.comic_25d_engine import comic_25d_engine
from video_swarm.free_video_pool import free_video_pool
from video_swarm.turbo_api_provider import turbo_api_provider

logger = logging.getLogger("turath.video_router")


@dataclass
class VideoGenerationResult:
    mode_used: str
    raw_video_path: Path
    scene_clips: List[Path]
    hook_was_full_motion: bool = False


class VideoSwarmRouter:
    """Routes scene generation across 2.5D Comic, Free Video Pool, Hybrid Hook, and Turbo API."""

    async def produce_visual_master(
        self,
        script: ScriptPackage,
        target_duration_sec: float,
        job_id: Optional[str] = None,
        mode_override: Optional[str] = None,
        prefer_offline: bool = False,
        repair_scene_indices: Optional[Sequence[int]] = None,
    ) -> VideoGenerationResult:
        jid = job_id or uuid.uuid4().hex[:10]
        mode = mode_override or str(settings.get("production", "video_mode", default="hybrid_hook_25d"))
        work_dir = TEMP_DIR / f"vis_{jid}"
        work_dir.mkdir(parents=True, exist_ok=True)
        out_video = CLIPS_DIR / f"visual_{jid}.mp4"

        n_scenes = len(script.scenes)
        hook_full_motion = False

        # First ensure baseline 2.5D clips exist (ultra-fast guaranteed backbone + targeted scene repair)
        scene_clips = await comic_25d_engine.build_scene_clips(
            script=script,
            total_duration_sec=target_duration_sec,
            work_dir=work_dir,
            job_id=jid,
            prefer_offline=prefer_offline,
            only_indices=repair_scene_indices,
        )

        # Upgrade target scenes to full-motion video depending on selected strategy
        if not prefer_offline and mode in ("hybrid_hook_25d", "full_ai_video", "turbo_api"):
            if mode == "hybrid_hook_25d":
                # Hybrid Viral Hook Strategy: full-motion clip on scene 0 (first ~5s hook) + optional twist scene
                upgrade_indices = [0]
            else:
                upgrade_indices = list(range(n_scenes))

            if repair_scene_indices is not None:
                upgrade_indices = [i for i in upgrade_indices if i in repair_scene_indices]

            sem = asyncio.Semaphore(3)

            async def _upgrade(idx: int) -> bool:
                async with sem:
                    sc = script.scenes[idx]
                    dur = max(3.5, min(6.0, sc.end_sec - sc.start_sec))
                    motion_raw = work_dir / f"motion_raw_{idx:02d}.mp4"
                    clip: Optional[Path] = None
                    if mode == "turbo_api" and turbo_api_provider.is_configured():
                        clip = await turbo_api_provider.generate_clip(sc.visual_prompt, motion_raw, dur, jid)
                    else:
                        clip = await free_video_pool.generate_clip(sc.visual_prompt, motion_raw, dur, jid)
                        if not clip and mode == "hybrid_hook_25d" and turbo_api_provider.is_configured():
                            clip = await turbo_api_provider.generate_clip(sc.visual_prompt, motion_raw, dur, jid)

                    if clip and clip.exists():
                        await asyncio.to_thread(
                            self._conform_clip_1080x1920, clip, scene_clips[idx], dur
                        )
                        return True
                    return False

            results = await asyncio.gather(*(_upgrade(i) for i in upgrade_indices))
            hook_full_motion = bool(results and results[0])

        # Stitch all scene clips cleanly with beat-synced whip-pan / fast cuts
        await asyncio.to_thread(
            self._stitch_scenes_with_transitions, scene_clips, out_video, target_duration_sec
        )

        db.log_event(
            "INFO",
            "video_router",
            f"Visual master ready ({mode}, full_motion_hook={hook_full_motion}, scenes={n_scenes}) -> {out_video.name}",
            {"job_id": jid, "mode": mode},
        )
        return VideoGenerationResult(
            mode_used=mode,
            raw_video_path=out_video,
            scene_clips=scene_clips,
            hook_was_full_motion=hook_full_motion,
        )

    def _conform_clip_1080x1920(self, src_mp4: Path, dst_mp4: Path, target_dur: float) -> None:
        """Standardize any external AI video clip to 1080x1920 30fps yuv420p and exact duration."""
        ffmpeg = settings.resolve_ffmpeg()
        enc = settings.encoder_args()
        cmd = [
            ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
            "-stream_loop", "-1", "-i", str(src_mp4),
            "-t", f"{target_dur:.3f}",
            "-vf", "scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,fps=30,format=yuv420p",
            "-an",
            *enc,
            str(dst_mp4),
        ]
        subprocess.run(cmd, check=True, timeout=60)

    def _stitch_scenes_with_transitions(
        self, scene_clips: List[Path], output_mp4: Path, target_duration_sec: float
    ) -> None:
        """
        Stitch scene clips using fast whip-pan / slide xfade transitions on escalation beats,
        falling back to instant zero-loss concat demuxer if needed.
        """
        ffmpeg = settings.resolve_ffmpeg()
        enc = settings.encoder_args()
        output_mp4.parent.mkdir(parents=True, exist_ok=True)

        if len(scene_clips) == 1:
            subprocess.run(
                [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", str(scene_clips[0]), "-c", "copy", str(output_mp4)],
                check=True,
                timeout=30,
            )
            return

        # Probe exact durations for xfade offsets
        ffprobe = settings.resolve_ffprobe()
        durs: List[float] = []
        for c in scene_clips:
            r = subprocess.run(
                [ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", str(c)],
                capture_output=True, text=True, check=True,
            )
            durs.append(float(r.stdout.strip() or 4.0))

        # Apply snappy 0.16s whip-pan / zoom transitions across scenes
        trans_dur = 0.16
        transitions = ["slideleft", "wipeleft", "smoothleft", "slideright", "circleopen"]
        inputs: List[str] = []
        for c in scene_clips:
            inputs.extend(["-i", str(c)])

        fc_parts: List[str] = []
        for idx in range(len(scene_clips)):
            fc_parts.append(f"[{idx}:v]settb=AVTB,fps=30,format=yuv420p[v{idx}]")

        prev_label = "v0"
        cum_offset = max(0.5, durs[0] - trans_dur)
        for idx in range(1, len(scene_clips)):
            tr = transitions[(idx - 1) % len(transitions)]
            out_label = f"xf{idx}" if idx < len(scene_clips) - 1 else "vfinal"
            fc_parts.append(
                f"[{prev_label}][v{idx}]xfade=transition={tr}:duration={trans_dur:.2f}:offset={cum_offset:.3f}[{out_label}]"
            )
            prev_label = out_label
            cum_offset = max(cum_offset + 0.5, cum_offset + durs[idx] - trans_dur)

        cmd = [
            ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
            *inputs,
            "-filter_complex", ";".join(fc_parts),
            "-map", "[vfinal]",
            "-t", f"{target_duration_sec:.3f}",
            "-an",
            *enc,
            str(output_mp4),
        ]
        try:
            subprocess.run(cmd, check=True, timeout=90)
        except Exception as exc:
            logger.warning("xfade stitch fallback to fast concat (%s)", exc)
            concat_txt = output_mp4.with_suffix(".concat.txt")
            concat_txt.write_text(
                "\n".join(f"file '{p.resolve().as_posix()}'" for p in scene_clips), encoding="utf-8"
            )
            subprocess.run(
                [
                    ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                    "-f", "concat", "-safe", "0", "-i", str(concat_txt),
                    "-t", f"{target_duration_sec:.3f}",
                    "-an", *enc, str(output_mp4),
                ],
                check=True,
                timeout=60,
            )
            concat_txt.unlink(missing_ok=True)


video_router = VideoSwarmRouter()
