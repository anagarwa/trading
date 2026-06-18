#!/bin/bash

# Exit immediately if any command fails
set -e

PROJECT_ROOT="$HOME/code/trading"
ENV_FILE="$PROJECT_ROOT/.env"

echo "🚀 Starting Zerodha Direct Authentication Setup..."

# 1. Ensure the directory exists and navigate into it
mkdir -p "$PROJECT_ROOT"
cd "$PROJECT_ROOT"

# 2. Install required system packages and Python libraries
echo "📦 Installing Python dependencies and Nginx..."
sudo apt-get update -y
sudo apt-get install -y python3-pip python3-venv nginx

# Install Python packages globally or in user space for simplicity on this VM
pip3 install --upgrade pip
pip3 install flask kiteconnect requests python-dotenv

# 3. Create the local project .env file if it doesn't exist
if [ ! -f "$ENV_FILE" ]; then
    echo "📝 Creating initial .env file at $ENV_FILE..."
    cat << EOF > "$ENV_FILE"
KITE_API_KEY="PASTE_YOUR_ZERODHA_API_KEY_HERE"
KITE_API_SECRET="PASTE_YOUR_ZERODHA_API_SECRET_HERE"
KITE_ACCESS_TOKEN=""
EOF
    echo "⚠️ NOTE: Please edit $ENV_FILE later with your real credentials."
else
    echo "✅ Existing .env file found at $ENV_FILE. Skipping creation."
fi

# 4. Overwrite receiver.py with the direct .env token-updater engine
echo "🛠️ Configuring receiver.py..."
cat << 'EOF' > receiver.py
import os
from flask import Flask, request
from kiteconnect import KiteConnect
from dotenv import load_dotenv

# Load local environment files from the same directory
PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
ENV_FILE_PATH = os.path.join(PROJECT_ROOT, ".env")
load_dotenv(ENV_FILE_PATH)

app = Flask(__name__)

# Fetch Configuration variables
API_KEY = os.environ.get("KITE_API_KEY")
API_SECRET = os.environ.get("KITE_API_SECRET")

def update_local_env(token_value):
    """
    Safely parses the existing .env file, replaces or appends KITE_ACCESS_TOKEN,
    and writes it back out to the project root directory.
    """
    lines = []
    token_updated = False
    
    if os.path.exists(ENV_FILE_PATH):
        with open(ENV_FILE_PATH, "r") as f:
            lines = f.readlines()
            
    new_lines = []
    for line in lines:
        if line.strip().startswith("KITE_ACCESS_TOKEN="):
            new_lines.append(f'KITE_ACCESS_TOKEN="{token_value}"\n')
            token_updated = True
        else:
            new_lines.append(line)
            
    if not token_updated:
        new_lines.append(f'KITE_ACCESS_TOKEN="{token_value}"\n')
        
    with open(ENV_FILE_PATH, "w") as f:
        f.writelines(new_lines)

@app.route('/login-callback')
def callback():
    request_token = request.args.get('request_token')
    if not request_token:
        return "❌ Error: No request token provided by Zerodha.", 400
        
    try:
        if not API_KEY or "PASTE_YOUR" in API_KEY:
            return "❌ Error: Run-time keys missing inside your project .env file.", 500
            
        # 1. Handshake with Zerodha
        kite = KiteConnect(api_key=API_KEY)
        session_data = kite.generate_session(request_token, api_secret=API_SECRET)
        access_token = session_data["access_token"]
        
        # 2. Run sanity profile check validation
        kite.set_access_token(access_token)
        user_profile = kite.profile()
        user_name = user_profile.get("user_name", "Trader")
        
        # 3. Commit token to the project root .env file
        update_local_env(access_token)
        
        return f"""
        <div style="text-align: center; margin-top: 50px; font-family: sans-serif;">
            <h1 style="color: #2ecc71;">✅ Login Verified!</h1>
            <p style="font-size: 18px;">Welcome back, <strong>{user_name}</strong>.</p>
            <p style="font-size: 16px;">Your fresh access token is saved directly into <code>{ENV_FILE_PATH}</code>.</p>
        </div>
        """
    except Exception as e:
        return f"❌ Handshake or Saving Failed: {str(e)}", 500

if __name__ == "__main__":
    # Internal routing setup running on port 8080
    app.run(host="0.0.0.0", port=8080)
EOF

# 5. Overwrite the default Nginx routing block
echo "🌐 Configuring Nginx reverse proxy routing..."
sudo tee /etc/nginx/sites-available/default > /dev/null << 'EOF'
server {
    listen 80 default_server;
    listen [::]:80 default_server;

    server_name _;

    location /login-callback {
        proxy_pass http://127.0.0.1:8080/login-callback;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    }

    location / {
        return 404;
    }
}
EOF

# 6. Bounce Nginx to pick up new configurations
sudo systemctl restart nginx

echo "🎉 Script complete!"
echo "➡️ NEXT ACTION: Edit your variables using: nano $ENV_FILE"
echo "➡️ THEN RUN SCRIPT: python3 receiver.py"
EOF
