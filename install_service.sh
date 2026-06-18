#!/bin/bash

# Exit immediately if any command fails
set -e

SERVICE_NAME="zerodha-auth"
SERVICE_FILE="/etc/systemd/system/${SERVICE_NAME}.service"
WORKING_DIR="/home/agarwal_ankit51/code/trading"

echo "⚙️ Creating automated systemd service for Zerodha Auth..."

# Create the service file using sudo tee
sudo tee $SERVICE_FILE > /dev/null << EOF
[Unit]
Description=Zerodha Authentication Receiver Server
After=network.target nginx.service

[Service]
Type=simple
User=agarwal_ankit51
WorkingDirectory=${WORKING_DIR}
ExecStart=/usr/bin/python3 receiver.py
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

echo "🔄 Reloading systemd manager configuration..."
sudo systemctl daemon-reload

echo "🚀 Starting the ${SERVICE_NAME} service..."
sudo systemctl start $SERVICE_NAME

echo "✨ Enabling ${SERVICE_NAME} to run automatically on system boot..."
sudo systemctl enable $SERVICE_NAME

echo "--------------------------------------------------"
echo "✅ Setup Complete!"
echo "Your auth server is now a fully automated background system service."
echo "Check its running health status by typing: sudo systemctl status $SERVICE_NAME"
echo "--------------------------------------------------"
