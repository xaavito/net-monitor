#!/usr/bin/env bash
# Copies the app to the server and (re)installs the systemd service. Usage: deploy/deploy.sh [ssh-host]
set -euo pipefail
HOST="${1:-server}"
DIR=net-monitor
cd "$(dirname "$0")/.."

rsync -a --delete --exclude .git --exclude data --exclude config.toml --exclude __pycache__ ./ "$HOST:$DIR/"
ssh "$HOST" "bash -s" <<REMOTE
set -euo pipefail
cd ~/$DIR
mkdir -p data
# config.toml lives only on the server; created once from the example with server-specific overrides
if [ ! -f config.toml ]; then
  sed 's/^interval_minutes = 60/interval_minutes = 180/' config.example.toml > config.toml
fi
sed -e "s|__USER__|\$(whoami)|" -e "s|__DIR__|\$(pwd)|" deploy/netmon.service | sudo tee /etc/systemd/system/netmon.service > /dev/null
sudo systemctl daemon-reload
sudo systemctl enable netmon > /dev/null 2>&1
sudo systemctl restart netmon
sleep 3
systemctl --no-pager --lines=5 status netmon
REMOTE
