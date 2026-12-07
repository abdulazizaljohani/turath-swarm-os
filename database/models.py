"""Typed Pydantic data models shared across TURATH-SWARM OS modules."""
from __future__ import annotations

from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field


class HeritageSeed(BaseModel):
    seed_id: str
    region: str
    subgenre: str
    title: str
    source_url: str
    uploader: str = ""
    audio_path: str
    duration_sec: float
    bpm: float = 105.0
    beat_times: List[float] = Field(default_factory=list)
    vocal_onset_sec: float = 0.0
    fingerprint: str
    status: str = "ready"
    used_count: int = 0


class SceneDirective(BaseModel):
    scene_index: int
    start_sec: float
    end_sec: float
    lyric_line: str
    visual_prompt: str
    character_expression: str = "dramatic_shock"
    camera_motion: str = "crash_zoom"  # crash_zoom | comic_shake | whip_pan | parallax_push | freeze_frame
    comedy_fx: str = "none"  # none | speedlines | shock_flash | freeze_twist
    sfx_cue: str = "none"  # none | vine_shock | dramatic_whisper | punchline_ding | whip_whoosh | record_freeze
    act: str = "setup"  # setup | escalation | twist


class PlatformMetadata(BaseModel):
    tiktok_title: str
    tiktok_hashtags: List[str]
    youtube_title: str
    youtube_description: str
    youtube_hashtags: List[str]
    instagram_caption: str
    instagram_hashtags: List[str]


class ScriptPackage(BaseModel):
    seed_id: str
    region: str
    dialect_label: str
    visual_style: str
    visual_style_label_ar: str
    character_bible: str
    story_premise_ar: str
    lyrics_full_tashkeel: str  # Kept synced with suno_lyrics_phonetic (always starts with [start with singer, no music intro])
    suno_lyrics_phonetic: str = ""  # Exact Suno v6 phonetic transcription per 7-dialect rules
    lyric_lines: List[str]  # Suno phonetic lines
    display_lyric_lines: List[str] = Field(default_factory=list)  # Clean viewer-facing subtitle lines
    suno_style_prompt: str
    target_duration_sec: float = 46.0
    scenes: List[SceneDirective]
    metadata: PlatformMetadata
    overlap_ratio: float = 0.0
    adab_verified: bool = True
    phonetics_verified: bool = True
    diacritic_density: float = 0.0
    original_transcript: str = ""


class QualityReport(BaseModel):
    passed: bool
    vocal_onset_sec: float
    duration_sec: float
    width: int
    height: int
    lufs: float
    black_frame_ratio: float
    watermark_detected: bool
    smart_crop_applied: bool = False
    gemini_vision_passed: bool = True
    gemini_vision_notes: str = ""
    failed_scenes: List[int] = Field(default_factory=list)
    reasons: List[str] = Field(default_factory=list)


class AccountProfile(BaseModel):
    account_id: str
    name: str
    role: str = "publisher"  # publisher | generator
    platform: str  # tiktok | youtube_shorts | instagram_reels | suno_v6 | google_ultra | qwen | imagine_art | meta_vibes
    niche_region: str = "all"
    profile_dir: str
    proxy_url: Optional[str] = None
    daily_cap: int = 8
    posts_today: int = 0
    is_logged_in: bool = False
    enabled: bool = True
    last_post_at: Optional[str] = None


class JobRecord(BaseModel):
    job_id: str
    seed_id: str
    stage: str
    worker_id: Optional[str] = None
    priority: int = 10
    region: str
    visual_style: str = ""
    video_mode: str = "hybrid_hook_25d"
    script_json: Optional[str] = None
    audio_path: Optional[str] = None
    raw_video_path: Optional[str] = None
    final_video_path: Optional[str] = None
    quality_report_json: Optional[str] = None
    repair_scenes_json: Optional[str] = None
    retry_count: int = 0
    cost_usd: float = 0.0
    error_msg: Optional[str] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None
    completed_at: Optional[str] = None
