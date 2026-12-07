"""
Module 9: Cloud-Ready Command Center & Android Mobile Director Studio API (dashboard/server.py)
Serves the Installable Android PWA on port 8080 with:
  - Optional Mobile PIN Security Middleware (HMAC-SHA256 HttpOnly cookie for safe Cloud HTTPS access)
  - Full Director's Freedom APIs: Live Studio Feed, Hold/Resume, Surgical 3-Tier Re-Render
    (subtitles_only / scenes_only / full_remix), Force Immediate Publish, Cancel
  - Live WebSocket telemetry, Fleet Management, 7-Dialect Suno Phonetics Lab, and Telegram Sync
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from brain.dialect_phonetics import (
    DIALECT_RULES_SPEC,
    SUNO_ZERO_INTRO_TAG,
    validate_and_enforce_dialect_phonetics,
)
from brain.gemini_showrunner import POLITE_SATIRE_BANK, VISUAL_STYLE_SPECS
from core.browser_manager import PLATFORM_LOGIN_URLS, browser_manager
from core.cloud_security import (
    COOKIE_NAME,
    discover_cloud_public_url,
    is_pin_enabled,
    sign_session_token,
    verify_pin_input,
    verify_session_cookie,
)
from core.config import IS_ANDROID_TERMUX, PROFILES_DIR, PUBLISHED_DIR, RENDERS_DIR, SEEDS_DIR, settings
from core.director_studio import director_studio
from core.self_healer import selector_registry
from core.swarm_orchestrator import orchestrator
from crawler.heritage_harvester import harvester
from database.queue_db import db
from mobile.telegram_remote import telegram_remote

logger = logging.getLogger("turath.dashboard")

STATIC_DIR = Path(__file__).resolve().parent / "static"

app = FastAPI(title="TURATH-SWARM OS Cloud Director Studio", version="3.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def cloud_pin_guard(request: Request, call_next):
    """Protect Cloud API & media routes with optional Mobile PIN cookie while keeping PWA shell & health open."""
    if not is_pin_enabled():
        return await call_next(request)
    path = request.url.path
    public_prefixes = ("/", "/manifest.json", "/sw.js", "/static/", "/api/health", "/api/auth/")
    if path in ("/", "/manifest.json", "/sw.js", "/api/health") or path.startswith(("/static/", "/api/auth/")):
        return await call_next(request)
    cookie_val = request.cookies.get(COOKIE_NAME)
    if not verify_session_cookie(cookie_val):
        return JSONResponse(status_code=401, content={"detail": "PIN_REQUIRED"})
    return await call_next(request)


if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
app.mount("/media/renders", StaticFiles(directory=str(RENDERS_DIR)), name="renders")
app.mount("/media/published", StaticFiles(directory=str(PUBLISHED_DIR)), name="published")


class AccountCreateReq(BaseModel):
    name: str
    role: str = "publisher"
    platform: str
    niche_region: str = "all"
    proxy_url: Optional[str] = None
    daily_cap: int = Field(default=8, ge=1, le=50)


class SettingsPatchReq(BaseModel):
    patch: Dict[str, Any]
    gemini_api_keys: Optional[str] = None
    fal_key: Optional[str] = None
    telegram_bot_token: Optional[str] = None
    telegram_allowed_chat_ids: Optional[str] = None


class AutopilotReq(BaseModel):
    enabled: bool


class TriggerJobReq(BaseModel):
    region: Optional[str] = None
    visual_style: Optional[str] = None
    video_mode: Optional[str] = None
    prefer_offline: bool = False


class PhoneticsPreviewReq(BaseModel):
    region: str = "saudi_gulf"
    custom_lines: Optional[List[str]] = None


class PinLoginReq(BaseModel):
    pin: str


class PinSetReq(BaseModel):
    pin: str = ""


class DirectorEditReq(BaseModel):
    edits: Dict[str, Any]
    rerender_tier: str = "subtitles_only"  # subtitles_only | scenes_only | full_remix
    auto_publish_after: bool = False
    prefer_offline: bool = False


class DirectorHoldReq(BaseModel):
    hold: bool


def build_telemetry_snapshot() -> Dict[str, Any]:
    cfg = settings.get_all()
    counts = db.count_jobs_today()
    costs = db.get_cost_summary()
    seeds_by_region = db.count_seeds_by_region()
    total_seeds = sum(seeds_by_region.values())
    sel_meta = selector_registry.snapshot().get("_meta", {})
    studio_feed = director_studio.list_studio_feed(limit=18)

    return {
        "autopilot_running": orchestrator.is_running,
        "daily_target": int(cfg["system"]["daily_target_videos"]),
        "concurrent_workers": int(cfg["system"]["concurrent_workers"]),
        "produced_today": counts.get("produced_today", 0),
        "published_today": counts.get("published_today", 0),
        "queued_count": counts.get("queued", 0),
        "in_flight_count": sum(
            counts.get(s, 0) for s in ("scripting", "audio_gen", "video_gen", "assembling", "critic_review", "publishing")
        ),
        "speed_per_hour": db.count_produced_last_hour(),
        "cost_today_usd": costs["today_usd"],
        "cost_total_usd": costs["total_usd"],
        "total_seeds": total_seeds,
        "seeds_by_region": seeds_by_region,
        "seed_bank_target": harvester.target_bank_size,
        "hw_encoder": settings.detect_hw_encoder(),
        "sqlite_journal_mode": db.get_journal_mode(),
        "gemini_keys_loaded": settings.gemini_key_count(),
        "self_healed_selectors": int(sel_meta.get("self_healed_count", 0)),
        "is_android_termux": IS_ANDROID_TERMUX,
        "telegram_bot_active": telegram_remote.is_configured,
        "cloud_public_url": discover_cloud_public_url(),
        "pin_enabled": is_pin_enabled(),
        "publish_grace_window_sec": int(cfg.get("cloud", {}).get("publish_grace_window_sec", 0)),
        "novnc_login_url": os.getenv("NOVNC_LOGIN_URL", "").strip() or cfg.get("mobile", {}).get("novnc_login_url", ""),
        "suno_zero_intro_tag": SUNO_ZERO_INTRO_TAG,
        "dialect_specs": {k: {"label_ar": v["label_ar"], "subvariants": v["subvariants"]} for k, v in DIALECT_RULES_SPEC.items()},
        "workers": db.list_workers(),
        "accounts": db.list_accounts(),
        "studio_feed": studio_feed,
        "recent_videos": [
            {
                "job_id": it["job_id"],
                "stage": it["stage"],
                "region": it["region"],
                "visual_style": it["visual_style"],
                "video_mode": it["video_mode"],
                "title": it["script_summary"].get("title", it["job_id"]),
                "url": it["video_url"],
                "cost_usd": it["cost_usd"],
                "updated_at": it["updated_at"],
            }
            for it in studio_feed[:12]
        ],
        "publish_records": db.list_publish_records(limit=25),
        "events": db.list_events(limit=35),
        "settings": cfg,
        "visual_style_specs": {k: v["label_ar"] for k, v in VISUAL_STYLE_SPECS.items()},
    }


@app.get("/", response_class=HTMLResponse)
async def index_page() -> FileResponse:
    idx = STATIC_DIR / "index.html"
    if not idx.exists():
        raise HTTPException(status_code=404, detail="Dashboard static index.html missing")
    return FileResponse(str(idx))


@app.get("/manifest.json")
async def pwa_manifest() -> FileResponse:
    return FileResponse(str(STATIC_DIR / "manifest.json"), media_type="application/manifest+json")


@app.get("/sw.js")
async def pwa_service_worker() -> FileResponse:
    return FileResponse(str(STATIC_DIR / "sw.js"), media_type="application/javascript")


@app.get("/api/health")
async def health() -> Dict[str, Any]:
    return {
        "status": "ok",
        "system": "TURATH-SWARM OS",
        "version": "3.0.0",
        "sqlite_wal": db.get_journal_mode(),
        "hw_encoder": settings.detect_hw_encoder(),
        "autopilot": orchestrator.is_running,
        "cloud_public_url": discover_cloud_public_url(),
    }


# ---------------- Mobile Cloud PIN Security ----------------

@app.get("/api/auth/status")
async def auth_status(request: Request) -> Dict[str, Any]:
    enabled = is_pin_enabled()
    authed = verify_session_cookie(request.cookies.get(COOKIE_NAME))
    return {"pin_enabled": enabled, "authenticated": authed}


@app.post("/api/auth/login")
async def auth_login(req: PinLoginReq, response: Response) -> Dict[str, Any]:
    if not verify_pin_input(req.pin):
        raise HTTPException(status_code=401, detail="رمز الحماية غير صحيح")
    tok = sign_session_token(req.pin.strip())
    response.set_cookie(
        key=COOKIE_NAME,
        value=tok,
        max_age=60 * 60 * 24 * 30,  # 30 days persistent on Android phone
        httponly=True,
        samesite="lax",
    )
    return {"ok": True, "authenticated": True}


@app.post("/api/auth/logout")
async def auth_logout(response: Response) -> Dict[str, Any]:
    response.delete_cookie(COOKIE_NAME)
    return {"ok": True}


@app.post("/api/cloud/pin")
async def update_cloud_pin(req: PinSetReq, response: Response) -> Dict[str, Any]:
    pin = req.pin.strip()
    os.environ["APP_ACCESS_PIN"] = pin
    settings.update({"cloud": {"access_pin": pin}})
    if pin:
        response.set_cookie(
            key=COOKIE_NAME,
            value=sign_session_token(pin),
            max_age=60 * 60 * 24 * 30,
            httponly=True,
            samesite="lax",
        )
    else:
        response.delete_cookie(COOKIE_NAME)
    db.log_event("INFO", "security", "Cloud Mobile PIN protection updated.")
    return {"ok": True, "pin_enabled": bool(pin)}


# ---------------- Director's Freedom Studio APIs ----------------

@app.get("/api/studio/feed")
async def get_studio_feed(limit: int = 24) -> Dict[str, Any]:
    return {"items": director_studio.list_studio_feed(limit=limit)}


@app.get("/api/studio/jobs/{job_id}")
async def get_studio_job(job_id: str) -> Dict[str, Any]:
    try:
        return director_studio.get_job_blueprint(job_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/studio/jobs/{job_id}/edit")
async def edit_studio_job(job_id: str, req: DirectorEditReq) -> Dict[str, Any]:
    try:
        return await director_studio.apply_edits_and_rerender(
            job_id=job_id,
            edits=req.edits,
            rerender_tier=req.rerender_tier,
            auto_publish_after=req.auto_publish_after,
            prefer_offline=req.prefer_offline,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        logger.exception("Director edit failed on %s: %s", job_id, exc)
        raise HTTPException(status_code=500, detail=str(exc))


@app.post("/api/studio/jobs/{job_id}/hold")
async def hold_studio_job(job_id: str, req: DirectorHoldReq) -> Dict[str, Any]:
    updated = db.set_director_hold(job_id, req.hold)
    if not updated:
        raise HTTPException(status_code=404, detail="Job not found")
    db.log_event(
        "INFO",
        "director_studio",
        f"Director {'held' if req.hold else 'released'} publish lock on {job_id}",
    )
    return {"ok": True, "job_id": job_id, "director_hold": bool(updated["director_hold"]), "stage": updated["stage"]}


@app.post("/api/studio/jobs/{job_id}/publish-now")
async def publish_studio_job_now(job_id: str) -> Dict[str, Any]:
    try:
        return await director_studio.publish_now(job_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.post("/api/studio/jobs/{job_id}/cancel")
async def cancel_studio_job(job_id: str) -> Dict[str, Any]:
    return director_studio.cancel_job(job_id)


# ---------------- 7-Dialect Suno Phonetics Live Preview ----------------

@app.post("/api/phonetics/preview")
async def preview_dialect_phonetics(req: PhoneticsPreviewReq) -> Dict[str, Any]:
    dkey = req.region if req.region in DIALECT_RULES_SPEC else "saudi_gulf"
    if req.custom_lines:
        lines = req.custom_lines
        disp_override = None
    else:
        tpl = POLITE_SATIRE_BANK[dkey][0]
        lines = tpl["suno_lines"]
        disp_override = tpl["display_lines"]
    audit = validate_and_enforce_dialect_phonetics(lines, region=dkey, display_lines_override=disp_override)
    return {
        "dialect_key": audit.dialect_key,
        "label_ar": DIALECT_RULES_SPEC[audit.dialect_key]["label_ar"],
        "valid": audit.valid,
        "diacritic_density": audit.diacritic_density,
        "suno_lyrics": audit.suno_lyrics,
        "display_lines": audit.display_lines,
        "fixes_applied": audit.fixes_applied,
        "errors": audit.errors,
    }


# ---------------- Swarm Telemetry, Settings & Fleet ----------------

@app.get("/api/telemetry")
async def get_telemetry() -> Dict[str, Any]:
    return build_telemetry_snapshot()


@app.post("/api/settings")
async def update_settings(req: SettingsPatchReq) -> Dict[str, Any]:
    updated = settings.update(req.patch)
    if req.gemini_api_keys is not None or req.fal_key is not None:
        settings.set_runtime_api_keys(gemini_keys=req.gemini_api_keys, fal_key=req.fal_key)
    if req.telegram_bot_token:
        os.environ["TELEGRAM_BOT_TOKEN"] = req.telegram_bot_token.strip()
        if req.telegram_allowed_chat_ids is not None:
            os.environ["TELEGRAM_ALLOWED_CHAT_IDS"] = req.telegram_allowed_chat_ids.strip()
        await telegram_remote.start()
    db.log_event("INFO", "dashboard", "Updated live swarm settings from Command Center.")
    return {"ok": True, "settings": updated, "telegram_bot_active": telegram_remote.is_configured}


@app.post("/api/autopilot")
async def toggle_autopilot(req: AutopilotReq) -> Dict[str, Any]:
    if req.enabled:
        await orchestrator.start()
    else:
        await orchestrator.stop()
    return {"ok": True, "autopilot_running": orchestrator.is_running}


@app.get("/api/accounts")
async def list_accounts() -> List[Dict[str, Any]]:
    return db.list_accounts()


@app.post("/api/accounts")
async def add_account(req: AccountCreateReq) -> Dict[str, Any]:
    if req.platform not in PLATFORM_LOGIN_URLS:
        raise HTTPException(status_code=400, detail=f"Unknown platform: {req.platform}")
    aid = f"acc_{req.platform}_{uuid.uuid4().hex[:8]}"
    pdir = browser_manager.profile_path(aid)
    saved = db.upsert_account(
        {
            "account_id": aid,
            "name": req.name.strip() or f"{req.platform} #{aid[-4:]}",
            "role": req.role,
            "platform": req.platform,
            "niche_region": req.niche_region,
            "profile_dir": str(pdir),
            "proxy_url": req.proxy_url.strip() if req.proxy_url else None,
            "daily_cap": req.daily_cap,
            "is_logged_in": False,
            "enabled": True,
        }
    )
    db.log_event("INFO", "fleet", f"Added account '{saved['name']}' ({req.platform}, cap={req.daily_cap}/day)")
    return {"ok": True, "account": saved}


@app.delete("/api/accounts/{account_id}")
async def remove_account(account_id: str) -> Dict[str, Any]:
    deleted = db.delete_account(account_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Account not found")
    return {"ok": True}


@app.post("/api/accounts/{account_id}/login")
async def one_click_login(account_id: str) -> Dict[str, Any]:
    accs = [a for a in db.list_accounts() if a["account_id"] == account_id]
    if not accs:
        raise HTTPException(status_code=404, detail="Account not found")
    acc = accs[0]

    async def _bg_login() -> None:
        ok = await browser_manager.launch_interactive_login(
            account_id=acc["account_id"],
            platform=acc["platform"],
            profile_dir=acc["profile_dir"],
            proxy_url=acc.get("proxy_url"),
        )
        if ok:
            db.mark_account_login(acc["account_id"], True)
            db.log_event("INFO", "fleet", f"Persistent session saved for {acc['name']} ({acc['platform']})")

    asyncio.create_task(_bg_login())
    return {
        "ok": True,
        "message": f"تم فتح متصفح الجلسة الدائمة لـ {acc['name']} (في السحابة افتح رابط noVNC على منفذ 6080 لتسجيل الدخول من جوالك مرة واحدة).",
    }


@app.post("/api/accounts/{account_id}/mark-logged-in")
async def mark_logged_in(account_id: str, logged_in: bool = True) -> Dict[str, Any]:
    db.mark_account_login(account_id, logged_in)
    return {"ok": True, "account_id": account_id, "is_logged_in": logged_in}


@app.post("/api/harvester/trigger")
async def trigger_harvest() -> Dict[str, Any]:
    asyncio.create_task(harvester.harvest_round(max_queries_per_round=4))
    return {"ok": True, "message": "تم إطلاق جولة حصاد التراث في الخلفية"}


@app.post("/api/jobs/trigger")
async def trigger_single_job(req: TriggerJobReq) -> Dict[str, Any]:
    region = req.region or "saudi_gulf"
    seed = db.pop_next_seed(preferred_region=region)
    if not seed:
        raise HTTPException(
            status_code=400,
            detail="بنك التراث فارغ حالياً. اضغط على زر حصاد التراث أو شغّل الاختبار الذاتي لإضافة بذرة لحن.",
        )
    mode = req.video_mode or str(settings.get("production", "video_mode", default="hybrid_hook_25d"))
    style = req.visual_style or ""
    jid = db.enqueue_job(seed_id=seed["seed_id"], region=seed["region"], visual_style=style, video_mode=mode, priority=1)
    job = db.get_job(jid)
    if not orchestrator.is_running and job:
        asyncio.create_task(
            orchestrator.execute_single_job(job, worker_id="dashboard-instant", prefer_offline=req.prefer_offline)
        )
    return {"ok": True, "job_id": jid}


@app.websocket("/ws/telemetry")
async def telemetry_ws(ws: WebSocket) -> None:
    if is_pin_enabled() and not verify_session_cookie(ws.cookies.get(COOKIE_NAME)):
        await ws.close(code=1008)
        return
    await ws.accept()
    try:
        while True:
            await ws.send_json(build_telemetry_snapshot())
            await asyncio.sleep(1.5)
    except WebSocketDisconnect:
        return
    except Exception:
        return
