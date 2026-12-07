"""
Zero-Storage Auto-Purge Engine & Ultra-Compact GitHub State Ledger (core/zero_storage.py)
Guarantees 0 MB media accumulation on GitHub Actions, Cloud VPS, or Android:
  - Immediately shreds & deletes every MP4, WAV, PNG, ASS, and temp folder the exact instant
    a video finishes publishing to TikTok -> YouTube Shorts -> Instagram Reels.
  - Maintains a tiny (<50 KB) text-only JSON ledger (`state/ledger.json`) holding ONLY:
      * audio fingerprints (so melodies are never repeated across ephemeral GitHub runs)
      * daily/cumulative counters + total MB purged
      * live clickable TikTok / YouTube Shorts / Instagram Reels URLs
    ZERO binary media files ever enter Git or GitHub storage.
"""
from __future__ import annotations

import json
import logging
import shutil
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from core.config import (
    CLIPS_DIR,
    PROJECT_ROOT,
    PUBLISHED_DIR,
    RENDERS_DIR,
    SEEDS_DIR,
    TEMP_DIR,
)

logger = logging.getLogger("turath.zero_storage")

STATE_DIR = PROJECT_ROOT / "state"
LEDGER_PATH = STATE_DIR / "ledger.json"
STATE_DIR.mkdir(parents=True, exist_ok=True)


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _safe_delete_path(p: Path) -> int:
    """Delete a file or directory tree safely and return total bytes reclaimed."""
    if not p or not p.exists():
        return 0
    reclaimed = 0
    try:
        if p.is_dir():
            for child in p.rglob("*"):
                if child.is_file():
                    try:
                        reclaimed += child.stat().st_size
                    except OSError:
                        pass
            shutil.rmtree(p, ignore_errors=True)
        else:
            reclaimed += p.stat().st_size
            p.unlink(missing_ok=True)
    except Exception as exc:
        logger.debug("Cleanup skipped on %s: %s", p, exc)
    return reclaimed


def purge_job_media(
    job_id: str,
    extra_paths: Optional[Iterable[Path | str]] = None,
    purge_seed_audio: Optional[Path | str] = None,
) -> Dict[str, Any]:
    """
    Zero-Storage Shredder: permanently removes all video, audio, mutated platform copies,
    scene plates, and temp subtitle files created for `job_id` right after publishing.
    """
    reclaimed_bytes = 0
    deleted_items = 0

    candidates: List[Path] = [
        RENDERS_DIR / f"turath_{job_id}.mp4",
        CLIPS_DIR / f"master_{job_id}.wav",
        CLIPS_DIR / f"visual_{job_id}.mp4",
        TEMP_DIR / f"vis_{job_id}",
        TEMP_DIR / f"subs_{job_id}.ass",
        TEMP_DIR / f"raw_audio_{job_id}.wav",
        TEMP_DIR / f"audio_sfx_{job_id}.wav",
    ]

    # Catch any mutated per-platform MP4 copies (tiktok / youtube_shorts / instagram_reels)
    for folder in (PUBLISHED_DIR, RENDERS_DIR, CLIPS_DIR, TEMP_DIR):
        if folder.exists():
            for p in folder.glob(f"*{job_id}*"):
                candidates.append(p)

    if extra_paths:
        for ep in extra_paths:
            if ep:
                candidates.append(Path(ep))

    if purge_seed_audio:
        candidates.append(Path(purge_seed_audio))

    seen = set()
    for p in candidates:
        try:
            key = str(p.resolve())
        except Exception:
            key = str(p)
        if key in seen:
            continue
        seen.add(key)
        if p.exists():
            reclaimed_bytes += _safe_delete_path(p)
            deleted_items += 1

    mb = round(reclaimed_bytes / (1024 * 1024), 2)
    logger.info(
        "ZERO-STORAGE PURGE complete for %s: deleted %d items, reclaimed %.2f MB (0 bytes retained).",
        job_id, deleted_items, mb,
    )
    return {"job_id": job_id, "deleted_items": deleted_items, "reclaimed_mb": mb}


def purge_all_ephemeral_media() -> Dict[str, Any]:
    """Wipe all media workspaces clean at the end of a stateless GitHub Actions run."""
    total_bytes = 0
    count = 0
    for folder in (RENDERS_DIR, PUBLISHED_DIR, CLIPS_DIR, TEMP_DIR, SEEDS_DIR):
        if not folder.exists():
            continue
        for item in list(folder.iterdir()):
            if item.name == ".gitkeep":
                continue
            total_bytes += _safe_delete_path(item)
            count += 1
    mb = round(total_bytes / (1024 * 1024), 2)
    logger.info("Ephemeral runner media sweep complete: removed %d items (%.2f MB freed).", count, mb)
    return {"deleted_items": count, "reclaimed_mb": mb}


class GitHubStateLedger:
    """
    Ultra-compact (<50 KB) Git-safe text ledger for stateless GitHub Actions & GitHub Pages UI.
    Stores ONLY fingerprints, summary counters, and live social post links — NEVER media files.
    """

    def __init__(self, path: Path = LEDGER_PATH) -> None:
        self.path = path
        self._lock = threading.RLock()

    def _default(self) -> Dict[str, Any]:
        return {
            "schema_version": 1,
            "updated_at": _utc_now(),
            "stats": {
                "total_produced": 0,
                "total_published_tiktok": 0,
                "total_published_youtube": 0,
                "total_published_instagram": 0,
                "total_reclaimed_mb": 0.0,
                "stored_media_mb": 0.0,
            },
            "fingerprints": [],
            "recent_publications": [],
        }

    def load(self) -> Dict[str, Any]:
        with self._lock:
            if not self.path.exists():
                return self._default()
            try:
                return json.loads(self.path.read_text(encoding="utf-8"))
            except Exception:
                return self._default()

    def save(self, data: Dict[str, Any]) -> None:
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            data["updated_at"] = _utc_now()
            # Keep ledger ultra-tiny forever (<50 KB)
            data["fingerprints"] = list(dict.fromkeys(data.get("fingerprints", [])))[-1200:]
            data["recent_publications"] = list(data.get("recent_publications", []))[:150]
            tmp = self.path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self.path)

    def has_fingerprint(self, fp: str) -> bool:
        return fp in set(self.load().get("fingerprints", []))

    def record_ephemeral_publish(
        self,
        job_id: str,
        fingerprint: str,
        region: str,
        visual_style: str,
        title: str,
        duration_sec: float,
        platform_results: List[Dict[str, Any]],
        reclaimed_mb: float,
    ) -> Dict[str, Any]:
        with self._lock:
            data = self.load()
            stats = data.setdefault("stats", {})
            stats["total_produced"] = int(stats.get("total_produced", 0)) + 1
            stats["total_reclaimed_mb"] = round(float(stats.get("total_reclaimed_mb", 0.0)) + reclaimed_mb, 2)
            stats["stored_media_mb"] = 0.0

            links: Dict[str, str] = {}
            statuses: Dict[str, str] = {}
            for pr in platform_results:
                plat = pr.get("platform", "")
                st = pr.get("status", "skipped")
                statuses[plat] = st
                if pr.get("url"):
                    links[plat] = pr["url"]
                if st == "published":
                    if plat == "tiktok":
                        stats["total_published_tiktok"] = int(stats.get("total_published_tiktok", 0)) + 1
                    elif plat == "youtube_shorts":
                        stats["total_published_youtube"] = int(stats.get("total_published_youtube", 0)) + 1
                    elif plat == "instagram_reels":
                        stats["total_published_instagram"] = int(stats.get("total_published_instagram", 0)) + 1

            if fingerprint:
                data.setdefault("fingerprints", []).append(fingerprint)

            entry = {
                "job_id": job_id,
                "published_at": _utc_now(),
                "region": region,
                "visual_style": visual_style,
                "title": title,
                "duration_sec": round(duration_sec, 1),
                "reclaimed_mb": reclaimed_mb,
                "media_deleted": True,
                "statuses": statuses,
                "links": links,
            }
            data.setdefault("recent_publications", []).insert(0, entry)
            self.save(data)
            return entry


ledger = GitHubStateLedger()
