# TURATH-SWARM OS — 24/7 Autonomous Cloud Swarm Image (Controlled 100% from Android Phone)
# Includes FFmpeg + HarfBuzz/libass + Playwright Stealth Chromium + noVNC one-time phone login desktop
FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    DISPLAY=:99

RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg libass9 libharfbuzz0b libfribidi0 libsndfile1 \
    fonts-hosny-amiri fonts-dejavu-core curl git \
    xvfb x11vnc fluxbox novnc websockify \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt /app/requirements.txt

RUN pip install --no-cache-dir torch torchaudio --index-url https://download.pytorch.org/whl/cpu \
    && pip install --no-cache-dir -r requirements.txt \
    && python -m playwright install chromium --with-deps

COPY . /app

RUN python core/setup_env.py

# Entrypoint launches virtual display + noVNC (port 6080 for 1-time Android phone login) + TURATH-SWARM OS (port 8080)
RUN printf '#!/usr/bin/env bash\nset -e\nXvfb :99 -screen 0 1366x860x24 &\nsleep 1\nfluxbox &\nx11vnc -display :99 -forever -nopw -shared -rfbport 5900 &\nwebsockify --web=/usr/share/novnc/ 6080 localhost:5900 &\nexec python main.py --autopilot --host 0.0.0.0 --port 8080\n' > /app/docker_entrypoint.sh \
    && chmod +x /app/docker_entrypoint.sh

EXPOSE 8080 6080
ENTRYPOINT ["/app/docker_entrypoint.sh"]
