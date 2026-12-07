"""
Ultra-Cheap Turbo API Video Provider (video_swarm/turbo_api_provider.py)
Optional one-click FAL_KEY integration supporting watermark-free ultra-low-cost models:
  - LTX-2 19B (~$0.0018/sec -> <$0.10 per complete 46s video)
  - LTX-2.3 Fast
  - H3 Max Turbo
Logs exact dollar expenditure to SQLite cost_ledger.
"""
from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
from typing import Dict, Optional

import httpx

from audio_swarm.fast_engines import _poll_fal_queue
from core.config import settings
from database.queue_db import db

logger = logging.getLogger("turath.turbo_api")

TURBO_MODEL_ENDPOINTS: Dict[str, Dict[str, object]] = {
    "fal-ai/ltx-2-19b/text-to-video": {"cost_per_sec": 0.0018, "label": "LTX-2 19B"},
    "fal-ai/ltx-2.3-fast/text-to-video": {"cost_per_sec": 0.0024, "label": "LTX-2.3 Fast"},
    "fal-ai/h3-max-turbo/text-to-video": {"cost_per_sec": 0.0032, "label": "H3 Max Turbo"},
}


class TurboAPIProvider:
    """Async fal.ai ultra-low-cost watermark-free video generator."""

    def is_configured(self) -> bool:
        return bool(os.getenv("FAL_KEY", "").strip())

    async def generate_clip(
        self,
        prompt: str,
        output_mp4: Path,
        duration_sec: float = 5.0,
        job_id: Optional[str] = None,
        model_override: Optional[str] = None,
    ) -> Optional[Path]:
        fal_key = os.getenv("FAL_KEY", "").strip()
        if not fal_key:
            return None

        endpoint = model_override or str(
            settings.get("production", "turbo_api_model", default="fal-ai/ltx-2-19b/text-to-video")
        )
        meta = TURBO_MODEL_ENDPOINTS.get(endpoint, {"cost_per_sec": 0.0018, "label": endpoint})
        num_frames = max(49, min(161, int(duration_sec * 24)))

        try:
            async with httpx.AsyncClient(timeout=150.0, follow_redirects=True) as client:
                res = await _poll_fal_queue(
                    client,
                    endpoint=endpoint,
                    payload={
                        "prompt": f"{prompt}, clean family-friendly comedy, no text, no watermark",
                        "aspect_ratio": "9:16",
                        "num_frames": num_frames,
                        "fps": 24,
                    },
                    fal_key=fal_key,
                    timeout_sec=140,
                )
                video_url = (res or {}).get("video", {}).get("url") or (res or {}).get("video_url")
                if not video_url:
                    return None
                dl = await client.get(video_url)
                dl.raise_for_status()
                output_mp4.parent.mkdir(parents=True, exist_ok=True)
                output_mp4.write_bytes(dl.content)

                cost = round(float(meta["cost_per_sec"]) * duration_sec, 5)
                db.record_cost("turbo_fal_api", cost, f"{meta['label']} {duration_sec:.1f}s clip", job_id)
                logger.info("Turbo API (%s) generated %.1fs clip ($%.4f) -> %s", meta["label"], duration_sec, cost, output_mp4.name)
                return output_mp4
        except Exception as exc:
            logger.warning("Turbo API video generation failed (%s): %s", endpoint, exc)
            return None


turbo_api_provider = TurboAPIProvider()
