#!/bin/bash

# Colors
RED='\033[0;31m'
NC='\033[0m'

echo -e "${RED}Stopping processes...${NC}"

# Kill Watchdog
if pgrep -f "watchdog.sh" > /dev/null; then
    pkill -f "watchdog.sh"
    echo "Watchdog stopped."
fi

# Kill Dashboard
if pgrep -f "dashboard/server.py" > /dev/null; then
    pkill -f "dashboard/server.py"
    echo "Dashboard Server stopped."
else
    echo "Dashboard Server not running."
fi

# Kill Bot
if pgrep -f "arbitrage.py" > /dev/null; then
    pkill -f "arbitrage.py"
    echo "Arbitrage Bot stopped."
else
    echo "Arbitrage Bot not running."
fi

echo "All stopped."
