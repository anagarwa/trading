# F&O starter (paper only)

Quick setup on the VM: `cd ~/trading && git pull && bash setup.sh`

The manual steps below are for reference.

Run these on the VM as your normal user, from this folder (~/trading).

1. Packages and environment
       sudo apt update && sudo apt install -y python3-venv unzip
       python3 -m venv venv && venv/bin/pip install -r requirements.txt
       cp env.example .env && chmod 600 .env && chmod 750 ~ && nano .env
2. Separate user for the judge (cannot read your files)
       sudo adduser --disabled-password --gecos "" judge
       sudo -u judge -H bash -c 'curl -fsSL https://claude.ai/install.sh | bash'
       sudo -u judge -H /home/judge/.local/bin/claude      # sign in with Pro, then /exit
       echo "$USER ALL=(judge) NOPASSWD: /home/judge/.local/bin/claude" | sudo tee /etc/sudoers.d/judge
3. Kite developer console: set redirect URL to https://127.0.0.1 and register the VM's static IP.
4. Run as a service
       sed "s|__USER__|$USER|g; s|__DIR__|$PWD|g" trading.service | sudo tee /etc/systemd/system/trading.service
       sudo systemctl daemon-reload && sudo systemctl enable --now trading
       journalctl -u trading -f
5. In Telegram: /login, open the link, log in. The page will fail to load; that is expected.
   Copy request_token from the address bar and send: /login THE_TOKEN
6. In market hours: /test <NIFTY option symbol priced low enough for one lot>

## Automatic login callback (optional)
1. `curl -fsSL https://tailscale.com/install.sh | sh && sudo tailscale up`; install Tailscale on your phone with the same account.
2. `sudo tailscale serve --bg 8080` (accept the HTTPS prompt), then `tailscale serve status` shows your https address.
3. In the Kite app set the redirect URL to `https://<that address>/kite/callback`.
4. Add `CALLBACK_PORT=8080` to `.env` and restart the service.
5. Send `/login`, open the link with Tailscale connected.

## Not built yet
Live orders, broker-side stop-loss, position reconciliation,
dashboard, holiday calendar (stale-price check blocks entries meanwhile).


## Dashboard
`bash setup.sh` installs it at `https://<host>/dashboard` (user `admin`, password in `.env`).

## Three paper plans
Option buying (F), hedged spread (S), stock intraday (E). Rs 10,000 and a Rs 3,000 loss limit each. Rules are in plans.py.
