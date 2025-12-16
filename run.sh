#!/bin/bash

# Configuration
TICKER="BTC"
SIZE="0.01"
MAX_POS="0.1"
LONG_THRESH="30"
SHORT_THRESH="30"

# Colors
GREEN='\033[0;32m'
NC='\033[0m' # No Color

echo -e "${GREEN}Starting Dashboard Server...${NC}"
# Check if server is already running
if pgrep -f "dashboard/server.py" > /dev/null; then
    echo "Dashboard server is already running."
else
    nohup venv/bin/python dashboard/server.py > logs/dashboard.log 2>&1 &
    echo "Dashboard started (PID: $!). Access at http://localhost:8000"
fi

echo -e "${GREEN}Starting Arbitrage Bot ($TICKER)...${NC}"
# Check if bot is already running
if pgrep -f "arbitrage.py" > /dev/null; then
    echo "Arbitrage bot is already running."
else
    nohup venv/bin/python arbitrage.py \
        --ticker $TICKER \
        --size $SIZE \
        --max-position $MAX_POS \
        --long-threshold $LONG_THRESH \
        --short-threshold $SHORT_THRESH \
        > logs/bot_output.log 2>&1 &
    
    echo "Bot started (PID: $!). Logs: logs/bot_output.log"
fi

echo -e "${GREEN}Opening Dashboard...${NC}"
sleep 1
open http://localhost:8000 2>/dev/null || xdg-open http://localhost:8000 2>/dev/null

echo "Done. Use ./stop.sh to stop all processes."
