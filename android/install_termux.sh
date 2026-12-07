#!/data/data/com.termux/files/usr/bin/bash
# TURATH-SWARM OS — Zero-Touch Android Termux Installer & 24/7 Auto-Boot Setup
# Run once inside Termux on your Android phone: bash android/install_termux.sh
set -euo pipefail

echo "========================================================================"
echo "  TURATH-SWARM OS — التثبيت الذاتي الكامل على جوال الأندرويد (Termux)"
echo "========================================================================"

APP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$APP_DIR"

echo "[1/5] تحديث حزم الأندرويد وتثبيت FFmpeg وPython ومكتبات الصوت والصور..."
pkg update -y
pkg install -y python ffmpeg git libsndfile libjpeg-turbo libpng openblas clang termux-api

echo "[2/5] منح صلاحية التخزين وبقاء المعالج نشطاً في الخلفية (WakeLock)..."
termux-wake-lock || true
termux-setup-storage || true

echo "[3/5] تثبيت حزم Python المتوافقة مع معمارية ARM64..."
python -m pip install --upgrade pip
pip install -r android/requirements_termux.txt

echo "[4/5] تجهيز الخطوط العربية (Cairo / Tajawal / Changa) والمؤثرات الصوتية..."
python core/setup_env.py

if [ ! -f ".env" ] && [ -f "config/.env.example" ]; then
  cp config/.env.example .env
fi

echo "[5/5] تفعيل التشغيل التلقائي 24/7 عند إعادة تشغيل الجوال (Termux:Boot)..."
mkdir -p "$HOME/.termux/boot"
cat > "$HOME/.termux/boot/turath_swarm_autostart.sh" <<EOF
#!/data/data/com.termux/files/usr/bin/bash
termux-wake-lock
cd "$APP_DIR"
nohup bash "$APP_DIR/android/termux_boot_autostart.sh" > "$APP_DIR/data/termux_daemon.log" 2>&1 &
EOF
chmod +x "$HOME/.termux/boot/turath_swarm_autostart.sh"
chmod +x "$APP_DIR/android/termux_boot_autostart.sh"

echo ""
echo "========================================================================"
echo "  تم التثبيت بنجاح 100%! جاري تشغيل المصنع وفتح التطبيق على جوالك..."
echo "  افتح في كروم الجوال: http://localhost:8080 واضغط (إضافة إلى الشاشة الرئيسية)"
echo "========================================================================"

termux-open-url "http://localhost:8080" >/dev/null 2>&1 || true
exec bash "$APP_DIR/android/termux_boot_autostart.sh"
