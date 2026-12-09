"""
Zero-Cost 2.5D Comic Animation Engine (video_swarm/comic_25d_engine.py)
Generates 8-12 character-consistent sequential plates via:
  1. Nano Banana 2 (Google AI Ultra / Gemini Image API — up to 1,000 images/day)
  2. Qwen Image / Pollinations.ai / Flux Free
  3. Built-in Multi-Style Arabian Satire Vector/Raster Plate Renderer (instant offline/fallback)
Then animates them at blazing speed via FFmpeg into 1080x1920 30fps dynamic comedy with:
  - Beat-Synced Crash Zoom, Comic Camera Shake, Whip-Pan Transitions
  - 2.5D Depth Parallax, Anime Speedlines, Shock Flash, Comedic Freeze-Frame Twist
  - Rapid Reaction Jump-Cuts & Targeted Single-Scene Repair
"""
from __future__ import annotations

import asyncio
import base64
import logging
import math
import os
import subprocess
import urllib.parse
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import httpx
import numpy as np
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter

from core.browser_manager import apply_stealth, browser_manager, human_pause
from core.config import TEMP_DIR, settings
from core.self_healer import self_healer
from database.models import SceneDirective, ScriptPackage
from database.queue_db import db

logger = logging.getLogger("turath.comic_25d")

STYLE_PALETTES: Dict[str, Dict[str, Tuple[int, int, int]]] = {
    "pixar_3d_satire": {
        "bg_top": (28, 52, 86), "bg_bot": (224, 152, 84), "accent": (255, 198, 72),
        "skin": (235, 190, 150), "outfit": (245, 243, 238), "shemagh": (196, 38, 46),
    },
    "arabic_2d_caricature": {
        "bg_top": (244, 226, 186), "bg_bot": (214, 158, 92), "accent": (184, 52, 42),
        "skin": (232, 184, 138), "outfit": (250, 247, 240), "shemagh": (175, 28, 38),
    },
    "claymation_comedy": {
        "bg_top": (68, 94, 88), "bg_bot": (196, 146, 108), "accent": (238, 174, 74),
        "skin": (228, 178, 142), "outfit": (236, 228, 214), "shemagh": (186, 56, 48),
    },
    "dramatic_comedy_anime": {
        "bg_top": (24, 34, 62), "bg_bot": (178, 72, 62), "accent": (255, 212, 64),
        "skin": (244, 206, 176), "outfit": (248, 248, 252), "shemagh": (210, 32, 54),
    },
    "deadpan_live_action": {
        "bg_top": (48, 58, 66), "bg_bot": (166, 144, 118), "accent": (216, 178, 106),
        "skin": (222, 176, 142), "outfit": (238, 234, 224), "shemagh": (162, 34, 42),
    },
    "retro_vhs_comedy": {
        "bg_top": (62, 46, 52), "bg_bot": (186, 132, 82), "accent": (244, 202, 102),
        "skin": (228, 180, 142), "outfit": (240, 232, 210), "shemagh": (176, 44, 46),
    },
}


def _create_speedlines_overlay(width: int, height: int, out_path: Path) -> Path:
    """Create crisp transparent PNG radial anime/comic speedlines overlay."""
    if out_path.exists():
        return out_path
    img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    cx, cy = width // 2, int(height * 0.44)
    max_r = int(math.hypot(width, height))
    rng = np.random.default_rng(2026)
    for i in range(92):
        angle = (2.0 * math.pi * i) / 92.0 + float(rng.uniform(-0.02, 0.02))
        inner_r = int(min(width, height) * float(rng.uniform(0.30, 0.46)))
        x0 = cx + int(math.cos(angle) * inner_r)
        y0 = cy + int(math.sin(angle) * inner_r)
        x1 = cx + int(math.cos(angle) * max_r)
        y1 = cy + int(math.sin(angle) * max_r)
        w = int(rng.integers(3, 11))
        alpha = int(rng.integers(105, 195))
        draw.line([(x0, y0), (x1, y1)], fill=(255, 248, 225, alpha), width=w)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path, "PNG")
    return out_path


def render_stylized_satire_plate(
    scene: SceneDirective,
    visual_style: str,
    width: int = 1080,
    height: int = 1920,
    out_path: Optional[Path] = None,
) -> Path:
    """
    High-craft stylized 9:16 multi-layer Arabian satirical cartoon/editorial illustration renderer
    with expressive face variations per scene, consistent character identity, architectural depth,
    and distinct per-style lighting/texture (used as instant zero-cost offline/fallback plate engine).
    """
    pal = STYLE_PALETTES.get(visual_style, STYLE_PALETTES["pixar_3d_satire"])
    idx = scene.scene_index

    # 1. Atmospheric gradient background (vectorized NumPy for <30ms render speed)
    yy = np.linspace(0.0, 1.0, height, dtype=np.float32)[:, None]
    top = np.array(pal["bg_top"], dtype=np.float32)
    bot = np.array(pal["bg_bot"], dtype=np.float32)
    # Shift hue slightly with act escalation (setup -> escalation -> dramatic twist)
    if scene.act == "escalation":
        bot = np.clip(bot * np.array([1.08, 0.94, 0.90]), 0, 255)
    elif scene.act == "twist":
        top = np.clip(top * np.array([0.82, 0.85, 1.12]), 0, 255)
        bot = np.clip(bot * np.array([1.15, 0.88, 0.72]), 0, 255)

    grad = (top * (1.0 - yy) + bot * yy)
    bg_arr = np.broadcast_to(grad[:, None, :], (height, width, 3)).astype(np.uint8).copy()

    # Radial warm spotlight glow behind character
    gx = np.linspace(-1.0, 1.0, width, dtype=np.float32)[None, :]
    gy = np.linspace(-1.0, 1.0, height, dtype=np.float32)[:, None]
    glow = np.exp(-((gx * 1.15) ** 2 + ((gy + 0.12) * 1.4) ** 2) * 2.4)
    accent = np.array(pal["accent"], dtype=np.float32)
    bg_arr = np.clip(bg_arr.astype(np.float32) + glow[:, :, None] * accent * 0.34, 0, 255).astype(np.uint8)

    img = Image.fromarray(bg_arr, mode="RGB")
    draw = ImageDraw.Draw(img, "RGBA")

    # 2. Architectural Arabian arches / majlis window backdrop (depth layer)
    arch_shift = ((idx % 4) - 1.5) * 35
    arch_color = (20, 18, 24, 58)
    for k in (-1, 0, 1):
        ax = int(width * 0.5 + k * 390 + arch_shift)
        draw.pieslice([ax - 170, 180, ax + 170, 520], 180, 360, fill=arch_color)
        draw.rectangle([ax - 170, 350, ax + 170, 1280], fill=arch_color)

    # Geometric Mashrabiya floor horizon & subtle vignette frame
    draw.rectangle([0, 1240, width, height], fill=(28, 22, 20, 155))
    for i in range(0, width + 120, 120):
        draw.line([(i, 1240), (i - 180 + (idx * 18) % 120, height)], fill=(255, 225, 165, 36), width=3)

    # 3. Expressive Consistent Protagonist (centered hero with expression & camera scale per scene)
    # Alternate medium/close-up reaction framing
    zoom_scale = 1.18 if idx % 2 == 1 or scene.act == "twist" else 1.0
    cx = int(width * 0.50 + math.sin(idx * 1.1) * 28)
    cy = int(height * 0.45)

    def sc(v: float) -> int:
        return int(v * zoom_scale)

    outline_col = (24, 18, 16, 255)
    outline_w = 8 if visual_style in ("arabic_2d_caricature", "dramatic_comedy_anime") else 4

    # Shoulders & crisp thobe / traditional attire
    draw.rounded_rectangle(
        [cx - sc(250), cy + sc(160), cx + sc(250), cy + sc(680)],
        radius=sc(120),
        fill=(*pal["outfit"], 255),
        outline=outline_col,
        width=outline_w,
    )
    # Traditional bisht/shawl gold trim
    draw.rectangle(
        [cx - sc(38), cy + sc(165), cx + sc(38), cy + sc(660)],
        fill=(*pal["accent"], 235),
        outline=outline_col,
        width=max(2, outline_w // 2),
    )

    # Flowing Shemagh / heritage headscarf drape behind neck
    draw.polygon(
        [
            (cx - sc(175), cy - sc(130)),
            (cx + sc(175), cy - sc(130)),
            (cx + sc(245), cy + sc(260)),
            (cx - sc(245), cy + sc(260)),
        ],
        fill=(*pal["shemagh"], 245),
        outline=outline_col,
    )
    # Checkered weave pattern accents on shemagh
    for stripe_y in range(cy - sc(90), cy + sc(240), sc(42)):
        draw.line(
            [(cx - sc(185), stripe_y), (cx + sc(185), stripe_y)],
            fill=(255, 245, 240, 130),
            width=max(3, sc(6)),
        )

    # Neck & Expressive Head
    draw.rectangle([cx - sc(46), cy + sc(85), cx + sc(46), cy + sc(195)], fill=(*pal["skin"], 255))
    head_box = [cx - sc(145), cy - sc(175), cx + sc(145), cy + sc(145)]
    draw.ellipse(head_box, fill=(*pal["skin"], 255), outline=outline_col, width=outline_w)

    # Subtle 3D cheekbone highlight
    draw.ellipse(
        [cx - sc(110), cy - sc(10), cx - sc(45), cy + sc(32)],
        fill=(255, 160, 140, 75),
    )
    draw.ellipse(
        [cx + sc(45), cy - sc(10), cx + sc(110), cy + sc(32)],
        fill=(255, 160, 140, 75),
    )

    # Headpiece top fold + black Agal double ring
    draw.pieslice([cx - sc(158), cy - sc(220), cx + sc(158), cy - sc(45)], 180, 360, fill=(252, 246, 242, 255), outline=outline_col, width=outline_w)
    draw.rounded_rectangle([cx - sc(150), cy - sc(178), cx + sc(150), cy - sc(138)], radius=sc(20), fill=(20, 20, 24, 255))
    draw.rounded_rectangle([cx - sc(144), cy - sc(146), cx + sc(144), cy - sc(118)], radius=sc(16), fill=(32, 32, 38, 255))

    # Expressive Facial Reactions matched to scene.character_expression
    expr = scene.character_expression
    eye_y = cy - sc(42)
    eye_dx = sc(56)

    if expr in ("dramatic_shock", "sweating_panic"):
        # Huge wide comedic shock eyes + tiny panicked pupils
        for sx in (-1, 1):
            ex = cx + sx * eye_dx
            draw.ellipse([ex - sc(38), eye_y - sc(42), ex + sc(38), eye_y + sc(42)], fill=(255, 255, 255, 255), outline=outline_col, width=5)
            draw.ellipse([ex - sc(11), eye_y - sc(11), ex + sc(11), eye_y + sc(11)], fill=(22, 18, 16, 255))
            # High raised arched eyebrows
            draw.arc([ex - sc(44), eye_y - sc(74), ex + sc(44), eye_y - sc(22)], 190, 350, fill=(28, 20, 16, 255), width=sc(12))
        # Open gasping O-mouth
        draw.ellipse([cx - sc(44), cy + sc(44), cx + sc(44), cy + sc(116)], fill=(120, 26, 36, 255), outline=outline_col, width=5)
        draw.arc([cx - sc(30), cy + sc(78), cx + sc(30), cy + sc(112)], 180, 360, fill=(235, 115, 120, 255), width=sc(10))
        # Iconic comic sweat drop on temple
        draw.polygon([(cx + sc(126), cy - sc(108)), (cx + sc(148), cy - sc(55)), (cx + sc(104), cy - sc(55))], fill=(115, 215, 255, 240))
        draw.ellipse([cx + sc(104), cy - sc(70), cx + sc(148), cy - sc(28)], fill=(115, 215, 255, 240))
    elif expr == "deadpan_stare":
        # Half-lidded stoic deadpan eyes
        for sx in (-1, 1):
            ex = cx + sx * eye_dx
            draw.ellipse([ex - sc(32), eye_y - sc(24), ex + sc(32), eye_y + sc(24)], fill=(255, 255, 255, 255), outline=outline_col, width=4)
            draw.ellipse([ex - sc(10), eye_y - sc(8), ex + sc(10), eye_y + sc(10)], fill=(20, 20, 20, 255))
            draw.rectangle([ex - sc(36), eye_y - sc(28), ex + sc(36), eye_y - sc(4)], fill=(*pal["skin"], 255))
            draw.line([(ex - sc(38), eye_y - sc(4)), (ex + sc(38), eye_y - sc(4))], fill=outline_col, width=sc(8))
            draw.line([(ex - sc(42), eye_y - sc(34)), (ex + sc(42), eye_y - sc(34))], fill=(26, 20, 16, 255), width=sc(12))
        draw.line([(cx - sc(46), cy + sc(78)), (cx + sc(46), cy + sc(78))], fill=outline_col, width=sc(9))
    elif expr in ("ecstatic_triumph", "sheepish_grin"):
        # Happy arched eyes + big proud grin
        for sx in (-1, 1):
            ex = cx + sx * eye_dx
            draw.arc([ex - sc(36), eye_y - sc(24), ex + sc(36), eye_y + sc(30)], 190, 350, fill=outline_col, width=sc(11))
            draw.arc([ex - sc(42), eye_y - sc(62), ex + sc(42), eye_y - sc(18)], 195, 345, fill=(28, 20, 16, 255), width=sc(12))
        draw.pieslice([cx - sc(64), cy + sc(36), cx + sc(64), cy + sc(118)], 0, 180, fill=(255, 255, 255, 255), outline=outline_col, width=5)
    else:
        # Stoic poetic pride (intense noble furrowed brows)
        for sx in (-1, 1):
            ex = cx + sx * eye_dx
            draw.ellipse([ex - sc(30), eye_y - sc(28), ex + sc(30), eye_y + sc(28)], fill=(255, 255, 255, 255), outline=outline_col, width=4)
            draw.ellipse([ex - sc(13), eye_y - sc(13), ex + sc(13), eye_y + sc(13)], fill=(26, 20, 16, 255))
            draw.ellipse([ex - sc(5), eye_y - sc(9), ex + sc(2), eye_y - sc(2)], fill=(255, 255, 255, 255))
        draw.line([(cx - sc(96), eye_y - sc(48)), (cx - sc(14), eye_y - sc(26))], fill=(28, 20, 16, 255), width=sc(14))
        draw.line([(cx + sc(96), eye_y - sc(48)), (cx + sc(14), eye_y - sc(26))], fill=(28, 20, 16, 255), width=sc(14))
        draw.arc([cx - sc(46), cy + sc(52), cx + sc(46), cy + sc(94)], 15, 165, fill=outline_col, width=sc(8))

    # Neat sculpted mustache (adds unmistakable Arabian comedic charm)
    draw.pieslice([cx - sc(62), cy + sc(22), cx, cy + sc(66)], 180, 360, fill=(28, 22, 18, 255))
    draw.pieslice([cx, cy + sc(22), cx + sc(62), cy + sc(66)], 180, 360, fill=(28, 22, 18, 255))

    # 4. Comedic Story Prop Emblem (coffee cup / alarm / glasses / baklava / USB) floating cleanly in foreground
    prop_x = cx + sc(200) if idx % 2 == 0 else cx - sc(200)
    prop_y = cy + sc(265)
    draw.ellipse([prop_x - 86, prop_y - 86, prop_x + 86, prop_y + 86], fill=(*pal["accent"], 235), outline=outline_col, width=6)
    # Stylized steaming cup / comedic sparkle icon inside medallion
    draw.rounded_rectangle([prop_x - 36, prop_y - 20, prop_x + 36, prop_y + 38], radius=12, fill=(252, 248, 240, 255), outline=outline_col, width=4)
    draw.arc([prop_x + 24, prop_y - 8, prop_x + 56, prop_y + 24], 270, 90, fill=(252, 248, 240, 255), width=6)
    draw.arc([prop_x - 20, prop_y - 54, prop_x, prop_y - 24], 90, 270, fill=(255, 255, 255, 230), width=5)
    draw.arc([prop_x + 4, prop_y - 58, prop_x + 24, prop_y - 26], 90, 270, fill=(255, 255, 255, 230), width=5)

    # 5. Style-specific finishing treatment
    if visual_style == "retro_vhs_comedy":
        arr = np.array(img)
        arr[::4, :, :] = (arr[::4, :, :].astype(np.float32) * 0.84).astype(np.uint8)
        img = Image.fromarray(arr)
    elif visual_style == "claymation_comedy":
        img = img.filter(ImageFilter.SMOOTH_MORE)
        img = ImageEnhance.Color(img).enhance(1.15)
    elif visual_style == "deadpan_live_action":
        img = ImageEnhance.Contrast(img).enhance(1.12)
        img = ImageEnhance.Color(img).enhance(0.86)
    else:
        img = ImageEnhance.Contrast(img).enhance(1.08)
        img = ImageEnhance.Color(img).enhance(1.18)

    dest = out_path or (TEMP_DIR / f"plate_{idx}_{uuid.uuid4().hex[:6]}.png")
    dest.parent.mkdir(parents=True, exist_ok=True)
    img.save(dest, "PNG")
    return dest


class Comic25DEngine:
    """
    Zero-Cost 2.5D Comic Animation Engine:
    Generates 8-12 character-consistent images (Nano Banana 2 -> Qwen Image -> Pollinations -> Flux Free -> Local Stylized Renderer)
    and transforms them via FFmpeg into beat-synced dynamic 2.5D animated scenes with camera shake, crash zoom,
    2.5D parallax drift, whip-pan transitions, anime speedlines, shock flash, and comedic freeze-frame twist.
    """

    async def generate_plate(
        self,
        scene: SceneDirective,
        visual_style: str,
        out_path: Path,
        job_id: Optional[str] = None,
        prefer_offline: bool = False,
    ) -> Path:
        if not prefer_offline:
            providers = list(
                settings.get(
                    "production",
                    "image_engine_priority",
                    default=["nano_banana_2", "qwen_image", "pollinations", "flux_free"],
                )
            )
            for prov in providers:
                ok = False
                if prov == "nano_banana_2":
                    ok = await self._gen_nano_banana_2(scene.visual_prompt, out_path, job_id)
                elif prov == "qwen_image":
                    ok = await self._gen_qwen_image(scene.visual_prompt, out_path, job_id)
                elif prov == "pollinations":
                    ok = await self._gen_pollinations(scene.visual_prompt, out_path, scene.scene_index, job_id)
                elif prov == "flux_free":
                    ok = await self._gen_flux_free(scene.visual_prompt, out_path, job_id)
                if ok and out_path.exists() and out_path.stat().st_size > 10_000:
                    await asyncio.to_thread(self._normalize_portrait_image, out_path)
                    return out_path

        # Guaranteed instant zero-cost stylized Arabian satirical plate fallback
        return await asyncio.to_thread(
            render_stylized_satire_plate, scene, visual_style, 1080, 1920, out_path
        )

    def _normalize_portrait_image(self, path: Path) -> None:
        """Center-crop and upscale any generated plate cleanly to 1080x1920 (9:16)."""
        w_t, h_t = 1080, 1920
        with Image.open(path) as im:
            im = im.convert("RGB")
            iw, ih = im.size
            target_ratio = w_t / h_t
            cur_ratio = iw / max(1, ih)
            if cur_ratio > target_ratio:
                new_w = int(ih * target_ratio)
                left = (iw - new_w) // 2
                im = im.crop((left, 0, left + new_w, ih))
            else:
                new_h = int(iw / target_ratio)
                top = (ih - new_h) // 2
                im = im.crop((0, top, iw, top + new_h))
            im = im.resize((w_t, h_t), Image.Resampling.LANCZOS)
            im.save(path, "PNG")

    async def _gen_nano_banana_2(self, prompt: str, out_path: Path, job_id: Optional[str]) -> bool:
        """Nano Banana 3 / Gemini Image API with automatic model fallback or Google AI persistent browser."""
        api_key = settings.next_gemini_key()
        if api_key:
            primary_img = str(settings.get("gemini", "image_model", default="gemini-nano-banana-3"))
            fallbacks_img = list(
                settings.get(
                    "gemini",
                    "fallback_image_models",
                    default=["gemini-3-pro-image", "gemini-3.1-flash-image", "gemini-3.1-flash-lite-image"],
                )
            )
            img_models = [primary_img] + [m for m in fallbacks_img if m != primary_img]
            payload = {
                "contents": [{"parts": [{"text": f"Generate a vertical 9:16 playful comedic cartoon animation frame, expressive characters wearing modest traditional Arabian thobe and shemagh, fully clothed, 100% family-friendly, no text, no watermarks: {prompt}"}]}],
                "generationConfig": {"responseModalities": ["IMAGE"]},
            }
            async with httpx.AsyncClient(timeout=25.0) as client:
                for model in img_models:
                    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
                    try:
                        r = await client.post(url, json=payload)
                        if r.status_code != 200:
                            logger.debug("Gemini Image %s HTTP %d; trying next model.", model, r.status_code)
                            continue
                        for cand in r.json().get("candidates", []):
                            for part in cand.get("content", {}).get("parts", []):
                                inline = part.get("inlineData") or part.get("inline_data")
                                if inline and inline.get("data"):
                                    out_path.parent.mkdir(parents=True, exist_ok=True)
                                    out_path.write_bytes(base64.b64decode(inline["data"]))
                                    db.record_cost("nano_banana_2", 0.0, f"{model} 9:16 plate", job_id)
                                    return True
                    except Exception as exc:
                        logger.debug("Gemini Image %s skipped: %s", model, exc)

        # Persistent Google AI Ultra browser session fallback
        accs = [a for a in db.list_accounts(role="generator", platform="google_ultra") if a["enabled"] and a["is_logged_in"]]
        if accs:
            try:
                async with browser_manager.open_context(accs[0]["profile_dir"], headless=True) as ctx:
                    page = ctx.pages[0] if ctx.pages else await ctx.new_page()
                    await apply_stealth(page)
                    await page.goto("https://gemini.google.com/app", wait_until="domcontentloaded", timeout=40000)
                    await self_healer.locate_and_act(page, "gemini_web", "prompt_input", action="fill", value=f"Create a 9:16 portrait image with no text: {prompt}")
                    await self_healer.locate_and_act(page, "gemini_web", "send_btn", action="click")
                    await asyncio.sleep(14.0)
                    img_src = await page.evaluate(
                        "() => { const imgs = document.querySelectorAll('model-response img'); return imgs.length ? imgs[imgs.length-1].src : ''; }"
                    )
                    if img_src and img_src.startswith("http"):
                        async with httpx.AsyncClient(timeout=30.0) as client:
                            resp = await client.get(img_src)
                            if resp.status_code == 200 and len(resp.content) > 10_000:
                                out_path.write_bytes(resp.content)
                                db.record_cost("nano_banana_2_ultra", 0.0, "Google AI Ultra Nano Banana 2", job_id)
                                return True
            except Exception as exc:
                logger.debug("Nano Banana 2 browser fallback skipped: %s", exc)
        return False

    async def _gen_qwen_image(self, prompt: str, out_path: Path, job_id: Optional[str]) -> bool:
        accs = [a for a in db.list_accounts(role="generator", platform="qwen") if a["enabled"] and a["is_logged_in"]]
        if not accs:
            return False
        try:
            async with browser_manager.open_context(accs[0]["profile_dir"], headless=True) as ctx:
                page = ctx.pages[0] if ctx.pages else await ctx.new_page()
                await apply_stealth(page)
                await page.goto("https://chat.qwen.ai", wait_until="domcontentloaded", timeout=40000)
                await self_healer.locate_and_act(page, "qwen_chat", "image_mode_btn", action="click", timeout_ms=4000)
                await self_healer.locate_and_act(page, "qwen_chat", "prompt_input", action="fill", value=f"9:16 portrait no text: {prompt}")
                await self_healer.locate_and_act(page, "qwen_chat", "send_btn", action="click")
                await asyncio.sleep(15.0)
                src = await page.evaluate(
                    "() => { const imgs = document.querySelectorAll('img[src*=\"oss-\"], img[alt*=\"image\" i]'); return imgs.length ? imgs[imgs.length-1].src : ''; }"
                )
                if src and src.startswith("http"):
                    async with httpx.AsyncClient(timeout=30.0) as client:
                        resp = await client.get(src)
                        if resp.status_code == 200 and len(resp.content) > 10_000:
                            out_path.write_bytes(resp.content)
                            db.record_cost("qwen_image", 0.0, "Qwen Image free plate", job_id)
                            return True
        except Exception as exc:
            logger.debug("Qwen Image skipped: %s", exc)
        return False

    async def _gen_pollinations(self, prompt: str, out_path: Path, seed_idx: int, job_id: Optional[str]) -> bool:
        """Free Pollinations.ai Flux 9:16 endpoint (nologo=true, $0)."""
        try:
            encoded = urllib.parse.quote(
                f"{prompt}, wearing modest traditional Arabian thobe and shemagh, fully clothed, 100% family-friendly, no text, no watermark, high detail"
            )
            url = f"https://image.pollinations.ai/prompt/{encoded}?width=768&height=1344&model=flux&nologo=true&seed={4200 + seed_idx}"
            async with httpx.AsyncClient(timeout=35.0, follow_redirects=True) as client:
                resp = await client.get(url)
                if resp.status_code == 200 and "image" in resp.headers.get("content-type", "") and len(resp.content) > 12_000:
                    out_path.parent.mkdir(parents=True, exist_ok=True)
                    out_path.write_bytes(resp.content)
                    db.record_cost("pollinations_flux", 0.0, "Pollinations Flux free plate", job_id)
                    return True
        except Exception as exc:
            logger.debug("Pollinations image skipped: %s", exc)
        return False

    async def _gen_flux_free(self, prompt: str, out_path: Path, job_id: Optional[str]) -> bool:
        fal_key = os.getenv("FAL_KEY", "").strip()
        if not fal_key:
            return False
        try:
            async with httpx.AsyncClient(timeout=45.0, follow_redirects=True) as client:
                r = await client.post(
                    "https://fal.run/fal-ai/flux/schnell",
                    headers={"Authorization": f"Key {fal_key}", "Content-Type": "application/json"},
                    json={"prompt": prompt, "image_size": "portrait_16_9", "num_inference_steps": 4},
                )
                if r.status_code == 200:
                    img_url = r.json().get("images", [{}])[0].get("url")
                    if img_url:
                        dl = await client.get(img_url)
                        if dl.status_code == 200:
                            out_path.write_bytes(dl.content)
                            db.record_cost("flux_schnell", 0.003, "Flux Schnell plate", job_id)
                            return True
        except Exception as exc:
            logger.debug("Flux free skipped: %s", exc)
        return False

    def animate_plate_to_clip(
        self,
        plate_path: Path,
        scene: SceneDirective,
        duration_sec: float,
        out_mp4: Path,
        speedlines_png: Path,
        fps: int = 30,
    ) -> Path:
        """
        Transform a single static comic plate into a punchy 2.5D animated video clip in ~1 second via FFmpeg:
        - Crash Zoom / Comic Camera Shake / 2.5D Parallax Push / Whip-Pan / Freeze-Frame Twist
        - Speedlines overlay & 3-frame white Shock Flash
        """
        ffmpeg = settings.resolve_ffmpeg()
        w, h = 1080, 1920
        frames = max(12, int(round(duration_sec * fps)))
        motion = scene.camera_motion

        # Overscan scale to 1296x2304 (1.20x) for smooth sub-pixel shake & whip-pan; 540x960 zoompan -> 1080x1920 upscale for 4x faster silky zoom
        ow, oh = 1296, 2304
        zw, zh = 540, 960
        base_scale = f"scale={ow}:{oh}:force_original_aspect_ratio=increase,crop={ow}:{oh}"
        mid_frame = max(14, frames // 2)
        uses_zoompan = False

        if motion == "crash_zoom":
            # Rapid punch-in zoom on first 0.4s + dynamic reaction cut micro-jump at midpoint
            uses_zoompan = True
            zoom_expr = f"if(lt(on,12),1.0+0.18*(on/12),if(gt(on,{mid_frame}),1.24,1.18+0.03*sin(on/5)))"
            motion_vf = (
                f"zoompan=z='{zoom_expr}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s={zw}x{zh}:fps={fps},"
                f"scale={w}:{h}:flags=bilinear"
            )
            pre_vf = f"scale={zw}:{zh}:force_original_aspect_ratio=increase,crop={zw}:{zh}"
        elif motion == "comic_shake":
            # High-energy beat-synced sinusoidal comedic tremor
            pre_vf = base_scale
            motion_vf = (
                f"crop={w}:{h}:"
                f"'max(0,min(iw-{w},(iw-{w})/2+28*sin(2*PI*t*11)*exp(-mod(t,1.2)*3.0)))':"
                f"'max(0,min(ih-{h},(ih-{h})/2+22*cos(2*PI*t*13)*exp(-mod(t,1.2)*3.0)))'"
            )
        elif motion == "whip_pan":
            # Fast horizontal whip-in settling into dynamic parallax framing
            pre_vf = base_scale
            motion_vf = (
                f"crop={w}:{h}:"
                f"'max(0,min(iw-{w},(iw-{w})*(1-exp(-t*7.5))*0.5+30*sin(t*1.6)))':"
                f"'max(0,min(ih-{h},(ih-{h})/2-18*t))'"
            )
        elif motion == "freeze_frame":
            # Dramatic punchline freeze-frame: crisp snap zoom + high-contrast spotlight vignette
            uses_zoompan = True
            zoom_expr = "if(lt(on,8),1.0+0.26*(on/8),1.26)"
            pre_vf = f"scale={zw}:{zh}:force_original_aspect_ratio=increase,crop={zw}:{zh}"
            motion_vf = (
                f"zoompan=z='{zoom_expr}':x='iw/2-(iw/zoom/2)':y='ih*0.44-(ih/zoom/2)':d={frames}:s={zw}x{zh}:fps={fps},"
                f"scale={w}:{h}:flags=bilinear,"
                "eq=contrast=1.18:saturation=0.55:brightness=0.02,vignette=PI/3.2"
            )
        else:
            # 2.5D Parallax Push: smooth cinematic push + gentle vertical parallax counter-drift
            uses_zoompan = True
            zoom_expr = f"1.0+0.14*(on/{frames})"
            pre_vf = f"scale={zw}:{zh}:force_original_aspect_ratio=increase,crop={zw}:{zh}"
            motion_vf = (
                f"zoompan=z='{zoom_expr}':x='iw/2-(iw/zoom/2)+10*sin(on/18)':y='ih/2-(ih/zoom/2)-12*(on/{frames})':d={frames}:s={zw}x{zh}:fps={fps},"
                f"scale={w}:{h}:flags=bilinear"
            )

        fx_chain = []
        if scene.comedy_fx == "shock_flash":
            # Crisp 3-frame white flash right at scene entry
            fx_chain.append("eq=brightness='if(lt(t,0.12),0.55*(1-t/0.12),0)'")

        # Use ultrafast preset on intermediate scene clips (final master encodes with full HW/veryfast settings)
        enc_name = settings.detect_hw_encoder()
        enc_args = (
            settings.encoder_args()
            if enc_name != "libx264"
            else ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "19", "-pix_fmt", "yuv420p"]
        )
        out_mp4.parent.mkdir(parents=True, exist_ok=True)
        in0_flags = ["-i", str(plate_path)] if uses_zoompan else ["-loop", "1", "-r", str(fps), "-t", f"{duration_sec:.3f}", "-i", str(plate_path)]

        if scene.comedy_fx == "speedlines" and speedlines_png.exists():
            # Blend dramatic anime speedlines PNG on top
            fc = (
                f"[0:v]{pre_vf},{motion_vf}"
                + ("," + ",".join(fx_chain) if fx_chain else "")
                + "[base];"
                f"[1:v]scale={w}:{h},format=rgba,colorchannelmixer=aa=0.72[lines];"
                f"[base][lines]overlay=0:0:eof_action=repeat,fps={fps},format=yuv420p[vout]"
            )
            cmd = [
                ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                *in0_flags,
                "-i", str(speedlines_png),
                "-filter_complex", fc,
                "-map", "[vout]",
                "-t", f"{duration_sec:.3f}",
                "-an",
                *enc_args,
                str(out_mp4),
            ]
        else:
            vf = f"{pre_vf},{motion_vf}" + ("," + ",".join(fx_chain) if fx_chain else "") + f",fps={fps},format=yuv420p"
            cmd = [
                ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                *in0_flags,
                "-vf", vf,
                "-t", f"{duration_sec:.3f}",
                "-an",
                *enc_args,
                str(out_mp4),
            ]

        subprocess.run(cmd, check=True, timeout=60)
        return out_mp4

    async def build_scene_clips(
        self,
        script: ScriptPackage,
        total_duration_sec: float,
        work_dir: Path,
        job_id: Optional[str] = None,
        prefer_offline: bool = False,
        only_indices: Optional[Sequence[int]] = None,
    ) -> List[Path]:
        """Generate plates & animate all (or targeted repair) scenes in parallel."""
        work_dir.mkdir(parents=True, exist_ok=True)
        speedlines_png = _create_speedlines_overlay(1080, 1920, TEMP_DIR / "fx_speedlines_1080x1920.png")

        n = len(script.scenes)
        durations: List[float] = []
        raw_total = sum(max(1.5, s.end_sec - s.start_sec) for s in script.scenes)
        scale_factor = total_duration_sec / max(1.0, raw_total)
        for s in script.scenes:
            durations.append(round(max(1.8, (s.end_sec - s.start_sec) * scale_factor), 3))
        # Adjust last scene so exact sum matches total_duration_sec
        diff = round(total_duration_sec - sum(durations), 3)
        durations[-1] = max(1.8, round(durations[-1] + diff, 3))

        sem = asyncio.Semaphore(max(2, min(6, os.cpu_count() or 2)))
        clip_paths: List[Path] = [work_dir / f"scene_{i:02d}.mp4" for i in range(n)]

        async def _process_one(idx: int) -> None:
            if only_indices is not None and idx not in only_indices and clip_paths[idx].exists():
                return
            async with sem:
                sc = script.scenes[idx]
                plate_path = work_dir / f"plate_{idx:02d}.png"
                await self.generate_plate(
                    scene=sc,
                    visual_style=script.visual_style,
                    out_path=plate_path,
                    job_id=job_id,
                    prefer_offline=prefer_offline,
                )
                await asyncio.to_thread(
                    self.animate_plate_to_clip,
                    plate_path,
                    sc,
                    durations[idx],
                    clip_paths[idx],
                    speedlines_png,
                )

        await asyncio.gather(*(_process_one(i) for i in range(n)))
        return clip_paths


comic_25d_engine = Comic25DEngine()
