#!/bin/bash

# Load Config
if [ -f "deploy_config.env" ]; then
    source deploy_config.env
else
    echo "Error: 'deploy_config.env' not found."
    echo "Please copy 'deploy_config.env.example' to 'deploy_config.env' and fill in your details."
    exit 1
fi

echo "Deploying to $EC2_USER@$EC2_HOST..."
echo "Key: $EC2_KEY"

# Ensure key has correct permissions
chmod 400 "$EC2_KEY"

# Sync files
# Exclude venv, logs, git, and local config files
rsync -avz \
    --exclude 'venv' \
    --exclude 'logs' \
    --exclude '.git' \
    --exclude '__pycache__' \
    --exclude '.DS_Store' \
    --exclude 'deploy_config.env' \
    -e "ssh -i $EC2_KEY -o StrictHostKeyChecking=no" \
    ./ "$EC2_USER@$EC2_HOST:$REMOTE_DIR"

echo "---------------------------------------------------"
echo "Deployment Complete!"
echo "To set up the server, run:"
echo "ssh -i $EC2_KEY $EC2_USER@$EC2_HOST"
echo "Then on the server run: cd $REMOTE_DIR && ./setup_ec2.sh"
echo "---------------------------------------------------"
