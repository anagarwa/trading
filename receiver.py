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
