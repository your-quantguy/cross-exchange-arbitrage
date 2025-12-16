#!/bin/bash

# Update and install dependencies
echo "Installing system dependencies..."
sudo apt-get update
sudo apt-get install -y python3-pip python3-venv tmux htop

# Create virtual environment if it doesn't exist
if [ ! -d "venv" ]; then
    echo "Creating virtual environment..."
    python3 -m venv venv
fi

# Activate venv
source venv/bin/activate

# Install requirements
echo "Installing Python requirements..."
pip install --upgrade pip
pip install -r requirements.txt

# Create logs directory
mkdir -p logs

# Clean up any potential Windows line endings if uploaded from Windows
sed -i 's/\r$//' run.sh stop.sh watchdog.sh

# Make scripts executable
chmod +x run.sh stop.sh watchdog.sh

# Check for .env
if [ ! -f ".env" ]; then
    echo "WARNING: .env file not found!"
    echo "Please create it: nano .env"
fi

echo "---------------------------------------------------"
echo "Setup complete!"
echo "To start the bot in the background:"
echo "  tmux new -s bot"
echo "  ./run.sh"
echo "---------------------------------------------------"

