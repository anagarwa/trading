#!/bin/bash

# Exit immediately if any command fails
set -e

PROJECT_ROOT="/home/agarwal_ankit51/code/trading"

echo "🧹 Reconfiguring Linux internal scheduler (crontab)..."

# Create a temporary file with just the native trading schedules
CRON_TEMP=$(mktemp)
cat << EOF > "$CRON_TEMP"
# ===========================================================================
# Native Trading Bot Scheduler (Times in UTC - Offset 5.5 Hours Behind IST)
# ===========================================================================

# 1. PRERUN SCAN: Runs at 9:00 AM IST (03:30 UTC), Mon-Fri
30 3 * * 1-5 cd $PROJECT_ROOT && /usr/bin/python3 main.py prerun >> $PROJECT_ROOT/logs/cron_prerun.log 2>&1

# 2. MARKET EXECUTION LOOPS: Runs at 9:20 AM, 11:20 AM, 1:20 PM, and 3:20 PM IST, Mon-Fri
20 3,5,7,9 * * 1-5 cd $PROJECT_ROOT && /usr/bin/python3 main.py run >> $PROJECT_ROOT/logs/cron_run.log 2>&1
EOF

# Load the clean schedule into the system crontab
crontab "$CRON_TEMP"
rm "$CRON_TEMP"

echo "--------------------------------------------------"
echo "🎉 Scheduler Sync Complete!"
echo "Old Docker cron entries are gone. Active schedule:"
echo "--------------------------------------------------"
crontab -l
