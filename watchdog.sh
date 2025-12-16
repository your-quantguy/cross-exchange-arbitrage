#!/bin/bash

# Configuration
LOG_FILE="logs/bot_output.log"
TIMEOUT_SEC=120
CHECK_INTERVAL=60

echo "Starting Watchdog for Arbitrage Bot..."
echo "Monitor: $LOG_FILE"
echo "Timeout: $TIMEOUT_SEC seconds"

while true; do
    # 1. Check if process is running
    if ! pgrep -f "arbitrage.py" > /dev/null; then
        echo "[$(date)] Bot ALERT: Process not running. Restarting..."
        ./run.sh
    else
        # 2. Check for freeze (File not modified)
        if [ -f "$LOG_FILE" ]; then
            # Check OS for stat syntax
            if [[ "$OSTYPE" == "linux-gnu"* ]]; then
                 # Linux
                 LAST_MOD=$(stat -c %Y "$LOG_FILE")
            elif [[ "$OSTYPE" == "darwin"* ]]; then
                 # Mac
                 LAST_MOD=$(stat -f %m "$LOG_FILE")
            else
                 # Fallback (Try Linux syntax, common in containers)
                 LAST_MOD=$(stat -c %Y "$LOG_FILE" 2>/dev/null || stat -f %m "$LOG_FILE")
            fi
            CURRENT=$(date +%s)
            DIFF=$((CURRENT - LAST_MOD))
            
            if [ $DIFF -gt $TIMEOUT_SEC ]; then
                echo "[$(date)] Bot ALERT: Process FROZEN (Last log: ${DIFF}s ago). Forcing Restart..."
                
                # Force Kill specifically the bot
                pkill -9 -f "arbitrage.py"
                
                # Wait for process to actually disappear
                echo "Waiting for process to exit..."
                count=0
                while pgrep -f "arbitrage.py" > /dev/null && [ $count -lt 10 ]; do
                    sleep 1
                    ((count++))
                done
                
                if pgrep -f "arbitrage.py" > /dev/null; then
                     echo "CRITICAL: Failed to kill process. Manual intervention required."
                else
                     echo "Process killed. Restarting..."
                     ./run.sh
                fi
            fi
        fi
    fi
    
    sleep $CHECK_INTERVAL
done
