#!/usr/bin/env bash
# Kripto Analist AI — Ubuntu/Debian sunucu kurulumu (Telegram botu olarak, 7/24).
# Kullanım (sunucuda, root olarak):
#   curl -fsSL https://raw.githubusercontent.com/erend3736/bundlr-network-testnet/claude/quirky-planck-4hqcys/kripto-analist-ai/kur.sh | bash
# Güncellemek için aynı komutu tekrar çalıştırın; ayarlarınız korunur.
set -euo pipefail

REPO="https://github.com/erend3736/bundlr-network-testnet.git"
BRANCH="claude/quirky-planck-4hqcys"
DIR="/opt/kripto-analist"
ENV_FILE="/etc/kripto-analist.env"
SERVICE="kripto-analist"

[ "$(id -u)" -eq 0 ] || { echo "Root olarak çalıştırın (sudo -i)."; exit 1; }

# Ubuntu'nun "needrestart" aracı kurulum sırasında hizmetleri yeniden başlatıp takılabiliyor; kapat.
export DEBIAN_FRONTEND=noninteractive NEEDRESTART_SUSPEND=1 NEEDRESTART_MODE=l

echo "==> Paketler kontrol ediliyor"
if ! (command -v git >/dev/null && python3 -c "import venv, ensurepip" 2>/dev/null); then
  echo "    (eksik paketler kuruluyor, 1-2 dakika)"
  apt-get update -qq
  apt-get install -y -qq python3 python3-venv git >/dev/null
fi

echo "==> Kod indiriliyor"
if [ -d "$DIR/.git" ]; then
  git -C "$DIR" fetch -q origin "$BRANCH" && git -C "$DIR" checkout -q -B "$BRANCH" FETCH_HEAD
else
  git clone -q -b "$BRANCH" "$REPO" "$DIR"
fi
APP="$DIR/kripto-analist-ai"

echo "==> Python ortamı hazırlanıyor (3-6 dakika sürebilir, ekran bir süre durgun kalabilir)"
python3 -m venv "$APP/.venv"
"$APP/.venv/bin/pip" install -q --upgrade pip
"$APP/.venv/bin/pip" install -q -r "$APP/requirements.txt"

if [ ! -f "$ENV_FILE" ]; then
  echo
  echo "==> Ayarlar (yazdıklarınız ekranda görünmez, yalnız bu sunucuda saklanır)"
  read -rsp "Telegram bot anahtarı (@BotFather'dan): " TG </dev/tty; echo
  read -rsp "Claude API anahtarı (console.anthropic.com): " AK </dev/tty; echo
  read -rp  "Telegram kullanıcı kimliğiniz (bilmiyorsanız boş bırakın): " UID_ </dev/tty
  umask 077
  cat > "$ENV_FILE" <<CONF
TELEGRAM_BOT_TOKEN=$TG
ANTHROPIC_API_KEY=$AK
TELEGRAM_IZINLI_KULLANICI=$UID_
ANALIST_OTOMATIK_TARAMA=orta:4
ANALIST_MIN_GUVEN=0.6
ANALIST_TARAMA_ADET=120
ANALIST_BORSA=binance
CONF
fi

cat > "/etc/systemd/system/$SERVICE.service" <<UNIT
[Unit]
Description=Kripto Analist AI (Telegram botu)
After=network-online.target
Wants=network-online.target

[Service]
WorkingDirectory=$APP
EnvironmentFile=$ENV_FILE
ExecStart=$APP/.venv/bin/python -m analist.telegram_bot
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
UNIT

systemctl daemon-reload
systemctl enable -q "$SERVICE"
systemctl restart "$SERVICE"

echo
echo "✅ Kurulum tamam. Bot çalışıyor."
if ! grep -q '^TELEGRAM_IZINLI_KULLANICI=[0-9]' "$ENV_FILE"; then
  echo "Son adım: Telegram'da botunuza /kimlik yazın, gelen numarayı şu komutla ekleyin:"
  echo "  sed -i 's/^TELEGRAM_IZINLI_KULLANICI=.*/TELEGRAM_IZINLI_KULLANICI=NUMARANIZ/' $ENV_FILE && systemctl restart $SERVICE"
fi
echo "Kayıtlar: journalctl -u $SERVICE -f   ·   Ayarlar: nano $ENV_FILE"
