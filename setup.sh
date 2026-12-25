#!/usr/bin/env bash
# One-step VM setup for the paper bot. Safe to re-run.
# Usage: bash setup.sh [hostname]   (default: <public-ip-with-dashes>.sslip.io)
set -euo pipefail

[ "$(id -u)" -ne 0 ] || { echo "Run as your normal user, not with sudo."; exit 1; }
DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$DIR"
CLAUDE=/home/judge/.local/bin/claude
step() { printf '\n== %s ==\n' "$*"; }

step "Packages"
sudo apt-get update -q
sudo apt-get install -y -q python3-venv curl nginx certbot python3-certbot-nginx

step "Python environment"
[ -x venv/bin/pip ] || python3 -m venv venv
venv/bin/pip install -q -r requirements.txt

step "Judge user and Claude Code"
id judge >/dev/null 2>&1 || sudo adduser --disabled-password --gecos "" judge
sudo test -x "$CLAUDE" || sudo -iu judge bash -c 'curl -fsSL https://claude.ai/install.sh | bash'
tmp=$(mktemp)
echo "$USER ALL=(judge) NOPASSWD: $CLAUDE" > "$tmp"
sudo visudo -cf "$tmp" >/dev/null
sudo install -m 440 -o root -g root "$tmp" /etc/sudoers.d/judge
rm -f "$tmp"
chmod 750 "$HOME"
if ! sudo -n -H -u judge "$CLAUDE" auth status >/dev/null 2>&1; then
  echo "Sign in with your Claude Pro account, then type /exit"
  sudo -iu judge "$CLAUDE"
fi

step "Settings (.env)"
[ -f .env ] || cp env.example .env
chmod 600 .env
setval() {                       # setval KEY VALUE
  sed -i "/^$1=/d" .env
  [ -z "$(tail -c1 .env)" ] || echo >> .env
  printf '%s=%s\n' "$1" "$2" >> .env
}
for key in KITE_API_KEY KITE_API_SECRET TELEGRAM_TOKEN TELEGRAM_CHAT_ID; do
  if ! grep -q "^$key=." .env; then
    read -rsp "Enter $key (hidden): " val; echo
    [ -n "$val" ] || { echo "$key is required"; exit 1; }
    setval "$key" "$val"
  fi
done
setval CALLBACK_PORT 8080
grep -q '^JUDGE_CMD=' .env || setval JUDGE_CMD "\"sudo -n -H -u judge $CLAUDE --model sonnet\""

grep -q '^DASHBOARD_PASSWORD=.' .env || setval DASHBOARD_PASSWORD "$(python3 -c 'import secrets;print(secrets.token_urlsafe(18))')"

step "Web callback (nginx + HTTPS)"
IP=$(curl -4 -fsS https://ifconfig.me)
HOST="${1:-${IP//./-}.sslip.io}"
CONF=/etc/nginx/conf.d/kite.conf
if ! { [ -f "$CONF" ] && grep -q "server_name $HOST;" "$CONF"; }; then
  sudo tee "$CONF" >/dev/null <<NGINX
server {
    listen 80;
    server_name $HOST;
    access_log off;

    location = /kite/callback {
        proxy_pass http://127.0.0.1:8080;
    }
    location / {
        return 404;
    }
}
NGINX
fi
grep -q 'location /dashboard' "$CONF" || sudo sed -i '/location = \/kite\/callback {/i \    location /dashboard {\n        proxy_pass http://127.0.0.1:8081;\n    }\n' "$CONF"
sudo nginx -t
sudo systemctl enable --now nginx
sudo systemctl reload nginx
if ! grep -q ssl_certificate "$CONF"; then
  sudo certbot --nginx -d "$HOST" --redirect
fi

step "Service"
sed "s|__USER__|$USER|g; s|__DIR__|$DIR|g" trading.service | sudo tee /etc/systemd/system/trading.service >/dev/null
sed -e "s|F&O paper bot|Trading dashboard|" -e "s|bot.py|dashboard.py|" -e "s|__USER__|$USER|g; s|__DIR__|$DIR|g" trading.service | sudo tee /etc/systemd/system/trading-dashboard.service >/dev/null
sudo systemctl daemon-reload
sudo systemctl enable trading-dashboard
sudo systemctl restart trading-dashboard
sudo systemctl enable trading
sudo systemctl restart trading

step "Checks"
sleep 5
echo "Service: $(systemctl is-active trading || true)"
code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 "https://$HOST/kite/callback" || true)
echo "Callback: HTTP $code (400 is correct here)"
echo "Dashboard: https://$HOST/dashboard  (user: admin; password: grep DASHBOARD_PASSWORD $DIR/.env)"
cat <<DONE

Left to do by hand:
 1. Google Cloud firewall: allow TCP 80 and 443.
 2. Kite app redirect URL: https://$HOST/kite/callback
 3. Kite developer profile: whitelist $IP
 4. Telegram: send /login
DONE
