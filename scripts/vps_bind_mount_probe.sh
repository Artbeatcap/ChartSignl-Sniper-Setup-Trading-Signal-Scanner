#!/usr/bin/bash
set -euo pipefail

docker exec setup-sniper sh -c "echo bind-mount-ok > /app/data/bind_mount_probe.txt; ls -la /app/data/bind_mount_probe.txt"
ls -la /root/setup-sniper/data/bind_mount_probe.txt
