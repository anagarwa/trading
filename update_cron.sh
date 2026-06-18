#!/bin/bash

# Define the new cron schedule in a temporary file
cat << 'EOF' > /tmp/new_cron_schedule
# ===========================================================================
# Native Trading Bot Scheduler (Times in UTC - Offset 5.5 Hours Behind IST)
# ===========================================================================

# 1. PRERUN SCAN: Runs at exactly 9:00 AM IST (03:30 UTC), Mon-Fri
30 3 * * 1-5 cd /home/agarwal_ankit51/code/trading && /home/agarwal_ankit51/.pyenv/shims/python3 main.py prerun >> /home/agarwal_ankit51/code/trading/logs/cron_prerun.log 2>&1

# 2. INTENSITY MARKET LOOPS: Runs at 9:15 AM IST (03:45 UTC) and then every hour at :15 until 3:15 PM IST (09:45 UTC), Mon-Fri
45 3,4,5,6,7,8,9 * * 1-5 cd /home/agarwal_ankit51/code/trading && /home/agarwal_ankit51/.pyenv/shims/python3 main.py run >> /home/agarwal_ankit51/code/trading/logs/cron_run.log 2>&1
EOF

# Load the new schedule into crontab (overwriting the old one)
crontab /tmp/new_cron_schedule

# Clean up the temporary file
rm /tmp/new_cron_schedule

echo "🚀 Crontab successfully cleared and updated to the hourly (:15) schedule!"
echo "-----------------------------------------------------------------------"
crontab -l
