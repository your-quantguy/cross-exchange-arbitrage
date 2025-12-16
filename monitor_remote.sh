#!/bin/bash

# Load Config
if [ -f "deploy_config.env" ]; then
    source deploy_config.env
else
    echo "Error: 'deploy_config.env' not found."
    exit 1
fi

echo "Setting up secure tunnel to $EC2_HOST..."
echo "Local Dashboard will be available at: http://localhost:8000"
echo "Press Ctrl+C to stop monitoring."

# Open SSH Tunnel
# -L 8000:localhost:8000 maps local port 8000 to remote port 8000
# -N means no remote command (just forward ports)
ssh -i "$EC2_KEY" -L 8000:localhost:8000 "$EC2_USER@$EC2_HOST" -N
