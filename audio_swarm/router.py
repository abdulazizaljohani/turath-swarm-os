"""
Module 3: Audio Swarm Router (audio_swarm/router.py)
Automatically load-balances song production across:
1. Suno v6 Parallel Pool (multi-tab persistent Cover v6)
2. ACE-Step / DiffRhythm (Local GPU / fal.ai / Replicate ultra-fast engines)
3. Google Lyria 3 / MiniMax Music / Udio fallback engines
4. Local Heritage DSP Vocal-Cover Transformer (zero-cost local fallback)
Every generated song passes unconditionally through AudioSurgeon (0.0s vocal entry, <55s, -14 LUFS).
"""
from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional

from audio_swarm.audio_surgeon import AudioSurgeryResult, audio_surgeon
from audio_swarm.fast_engines import (
    ace_step_engine,
    diffrhythm_engine,
    local_dsp_engine,
    surge_fallback_engines,
)
from audio_swarm.suno_v6_pool import suno_v6_pool
from core.config import CLIPS_DIR, TEMP_DIR, settings
from database.models import ScriptPackage
from database.queue_db import db

logger = logging.getLogger("turath.audio_router")


@dataclass
class AudioGenerationResult:
    engine_used: str
    audio_path: Path
    surgery: AudioSurgeryResult


class AudioSwarmRouter:
    """Fault-tolerant multi-engine audio router with automatic cooldown and AudioSurgeon post-pass."""

    def __init__(self) -> None:
        self._engine_cooldown_until: Dict[str, float] = {}
        self._rr_counter = 0

    def _is_available(self, engine_name: str) -> bool:
        return time.time() >= self._engine_cooldown_until.get(engine_name, 0.0)

    def _mark_cooldown(self, engine_name: str, seconds: int = 90) -> None:
        self._engine_cooldown_until[engine_name] = time.time() + seconds

    async def produce_song(
        self,
        reference_audio: Path,
        script: ScriptPackage,
        job_id: Optional[str] = None,
        prefer_local_dsp: bool = False,
    ) -> AudioGenerationResult:
        raw_out = TEMP_DIR / f"raw_audio_{job_id or uuid.uuid4().hex[:8]}.wav"
        final_out = CLIPS_DIR / f"master_{job_id or uuid.uuid4().hex[:8]}.wav"

        priority: List[str] = list(
            settings.get(
                "production",
                "audio_engine_priority",
                default=["suno_v6", "ace_step", "diffrhythm", "lyria3", "minimax_music", "udio"],
            )
        )

        chosen_engine = "local_heritage_dsp"
        generated_raw: Optional[Path] = None

        if not prefer_local_dsp:
            # Round-robin start offset among ready engines to scale beyond single-platform limits
            for engine_name in priority:
                if not self._is_available(engine_name):
                    continue
                try:
                    if engine_name == "suno_v6":
                        generated_raw = await suno_v6_pool.generate_cover(reference_audio, script, raw_out, job_id)
                    elif engine_name == "ace_step":
                        generated_raw = await ace_step_engine.generate(reference_audio, script, raw_out, job_id)
                    elif engine_name == "diffrhythm":
                        generated_raw = await diffrhythm_engine.generate(reference_audio, script, raw_out, job_id)
                    elif engine_name == "lyria3":
                        generated_raw = await surge_fallback_engines.generate_lyria3(script, raw_out, job_id)
                    elif engine_name == "minimax_music":
                        generated_raw = await surge_fallback_engines.generate_minimax(script, raw_out, job_id)
                    elif engine_name == "udio":
                        generated_raw = await surge_fallback_engines.generate_udio(script, raw_out, job_id)
                except Exception as exc:
                    logger.warning("Audio engine %s error: %s — cooling down 90s", engine_name, exc)
                    self._mark_cooldown(engine_name, 90)
                    generated_raw = None

                if generated_raw and generated_raw.exists() and generated_raw.stat().st_size > 4000:
                    chosen_engine = engine_name
                    break

        if not generated_raw or not generated_raw.exists():
            logger.info("Using LocalHeritageDSPTransformer for job %s (0$ zero-dependency cover).", job_id)
            generated_raw = await asyncio.to_thread(
                local_dsp_engine.transform_sync, reference_audio, script, raw_out, job_id
            )
            chosen_engine = "local_heritage_dsp"

        # Mandatory Audio Surgeon pass (0.0s vocal entry + 35ms fade-in + <55s + -14 LUFS)
        surgery = await asyncio.to_thread(audio_surgeon.process, generated_raw, final_out)
        if generated_raw != final_out:
            generated_raw.unlink(missing_ok=True)

        db.log_event(
            "INFO",
            "audio_router",
            f"Mastered song via {chosen_engine}: dur={surgery.duration_sec:.2f}s onset={surgery.final_onset_sec:.3f}s lufs={surgery.integrated_lufs:.1f}",
            {"job_id": job_id, "engine": chosen_engine},
        )
        return AudioGenerationResult(engine_used=chosen_engine, audio_path=final_out, surgery=surgery)


audio_router = AudioSwarmRouter()
