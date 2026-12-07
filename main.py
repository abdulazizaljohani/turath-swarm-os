"""
TURATH-SWARM OS — Main Entrypoint
Starts the Arabic RTL Command Center (http://localhost:8080) and optional 24/7 FULL AUTOPILOT Swarm.
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from contextlib import asynccontextmanager
from typing import AsyncIterator

import uvicorn

from core.config import settings
from core.setup_env import bootstrap_environment
from core.swarm_orchestrator import orchestrator
from dashboard.server import app

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger("turath.main")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="TURATH-SWARM OS — Autonomous Heritage Satire Media Factory")
    parser.add_argument("--host", default=None, help="Dashboard bind host (default from settings.json)")
    parser.add_argument("--port", type=int, default=None, help="Dashboard bind port (default 8080)")
    parser.add_argument("--autopilot", action="store_true", help="Start 24/7 FULL AUTOPILOT Swarm automatically on boot")
    parser.add_argument("--workers", type=int, default=None, help="Override concurrent swarm workers (5-12)")
    parser.add_argument("--setup-only", action="store_true", help="Bootstrap FFmpeg, Arabic fonts, SFX and exit")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    logger.info("Bootstrapping TURATH-SWARM OS environment (FFmpeg, Arabic Fonts, Comedic SFX)...")
    env_summary = bootstrap_environment(install_pip=False)
    logger.info("Environment verified: FFmpeg=%s | Fonts=%d | SFX=%d", env_summary["ffmpeg"], len(env_summary["fonts"]), len(env_summary["sfx"]))

    if args.setup_only:
        return

    if args.workers is not None:
        settings.update({"system": {"concurrent_workers": max(5, min(12, args.workers))}})

    auto_start = args.autopilot or bool(settings.get("system", "autopilot_enabled", default=False))

    from mobile.telegram_remote import telegram_remote

    @asynccontextmanager
    async def lifespan(_app) -> AsyncIterator[None]:
        if settings.get("mobile", "telegram_bot_enabled", default=True):
            await telegram_remote.start()
        if auto_start:
            logger.info("Auto-starting FULL AUTOPILOT 24/7 Swarm on boot...")
            await orchestrator.start()
        yield
        await telegram_remote.stop()
        if orchestrator.is_running:
            await orchestrator.stop()

    app.router.lifespan_context = lifespan

    host = args.host or str(settings.get("system", "dashboard_host", default="0.0.0.0"))
    port = args.port or int(settings.get("system", "dashboard_port", default=8080))
    logger.info("Launching TURATH-SWARM OS Command Center on http://localhost:%d", port)
    uvicorn.run(app, host=host, port=port, log_level="info")


if __name__ == "__main__":
    main()
