#!/usr/bin/env bash
# TURATH-SWARM OS — 1-Command 24/7 Cloud Swarm + Instant Encrypted HTTPS Android App Deploy
# Works on Oracle Cloud Free Tier (Always Free 24GB RAM!), Hetzner, DigitalOcean, AWS, GCP, or any Ubuntu VPS.
set -euo pipefail
cd "$(dirname "$0")/.."

echo "========================================================================"
echo "  TURATH-SWARM OS — نشر السحابة 24/7 + رابط HTTPS آمن لجوالك الأندرويد"
echo "========================================================================"

if ! command -v docker >/dev/null 2>&1; then
  echo "[1/4] تثبيت Docker تلقائياً..."
  curl -fsSL https://get.docker.com | sh
fi

if [ ! -f ".env" ]; then
  cp config/.env.example .env
  # Generate a secure 6-digit default Android PIN if none is configured
  RAND_PIN="$(shuf -i 100000-999999 -n 1 2>/dev/null || echo 482910)"
  echo "" >> .env
  echo "APP_ACCESS_PIN=${RAND_PIN}" >> .env
  echo "[!] تم إنشاء ملف .env برمز حماية مؤقت لجوالك: APP_ACCESS_PIN=${RAND_PIN}"
fi

mkdir -p data profiles config assets
rm -f data/cloudflared.log data/cloud_public_url.txt

echo "[2/4] بناء وتشغيل المصنع السحابي 24/7 + نفق Cloudflare HTTPS المشفّر..."
docker compose up -d --build

echo "[3/4] استخراج رابط HTTPS الآمن المباشر لجوالك الأندرويد..."
HTTPS_URL=""
for _ in $(seq 1 25); do
  if [ -f "data/cloudflared.log" ]; then
    HTTPS_URL="$(grep -oE 'https://[a-z0-9-]+\.trycloudflare\.com' data/cloudflared.log | tail -n 1 || true)"
    if [ -n "$HTTPS_URL" ]; then
      echo "$HTTPS_URL" > data/cloud_public_url.txt
      break
    fi
  fi
  sleep 1
done

SERVER_IP="$(curl -s --max-time 5 ifconfig.me || hostname -I | awk '{print $1}')"
echo ""
echo "========================================================================"
echo "  [4/4] المصنع السحابي TURATH-SWARM OS يعمل الآن 24/7 بنجاح!"
if [ -n "$HTTPS_URL" ]; then
  echo "  📱 افتح هذا الرابط الآمن في Chrome على جوالك الأندرويد واضغط (تثبيت التطبيق):"
  echo "     ${HTTPS_URL}"
else
  echo "  📱 افتح في Chrome على جوالك الأندرويد:"
  echo "     http://${SERVER_IP}:8080"
fi
echo "  🔐 شاشة تسجيل الدخول مرة واحدة (Suno / TikTok / YouTube / Instagram):"
echo "     http://${SERVER_IP}:6080/vnc.html"
echo "========================================================================"
