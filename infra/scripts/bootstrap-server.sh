#!/usr/bin/env bash
#
# Prepare a fresh Ubuntu 22.04/24.04 VPS to host HospitalityOS.
# Run ONCE, as root or with sudo, on a server you have just created:
#
#   ssh root@<ip> 'bash -s' < infra/scripts/bootstrap-server.sh
#
# What it does: installs Docker, creates a non-root deploy user, turns on
# the firewall, and enables unattended security updates.
#
# WHAT IT DOES NOT DO: create the server, buy the domain, or point DNS at
# it. Those need your provider account: see docs/01-platform/DEPLOYMENT.md.

set -euo pipefail

DEPLOY_USER="${DEPLOY_USER:-hospitality}"

[ "$(id -u)" -eq 0 ] || { echo "run as root or with sudo" >&2; exit 1; }

echo "==> System packages"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
# git to fetch the code, make for `make deploy-check` and friends, dnsutils
# for dig. A fresh Ubuntu server image has none of make or dig.
apt-get install -y -qq ca-certificates curl gnupg ufw unattended-upgrades \
  git make dnsutils

echo "==> Docker"
if ! command -v docker >/dev/null 2>&1; then
  install -m 0755 -d /etc/apt/keyrings
  curl -fsSL https://download.docker.com/linux/ubuntu/gpg \
    | gpg --dearmor -o /etc/apt/keyrings/docker.gpg
  chmod a+r /etc/apt/keyrings/docker.gpg
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.gpg] \
https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo "$VERSION_CODENAME") stable" \
    > /etc/apt/sources.list.d/docker.list
  apt-get update -qq
  apt-get install -y -qq docker-ce docker-ce-cli containerd.io \
    docker-buildx-plugin docker-compose-plugin
fi
systemctl enable --now docker

echo "==> Deploy user: ${DEPLOY_USER}"
if ! id "$DEPLOY_USER" >/dev/null 2>&1; then
  adduser --disabled-password --gecos "" "$DEPLOY_USER"
fi
# Docker group membership is effectively root on this host. That is the
# accepted trade for a single-purpose box; do not add anyone else to it.
usermod -aG docker "$DEPLOY_USER"

# Carry root's authorised keys over so you can log in as the deploy user.
if [ -f /root/.ssh/authorized_keys ]; then
  install -d -m 700 -o "$DEPLOY_USER" -g "$DEPLOY_USER" "/home/$DEPLOY_USER/.ssh"
  install -m 600 -o "$DEPLOY_USER" -g "$DEPLOY_USER" \
    /root/.ssh/authorized_keys "/home/$DEPLOY_USER/.ssh/authorized_keys"
fi

echo "==> Swap"
# A safety net on small servers, not extra capacity: a 2 GB server with one
# API worker peaks around 1.6 GB (DEPLOYMENT.md, "Server size"), and without
# swap a brief spike above that gets a container killed instead of slowed.
mem_mb=$(awk '/MemTotal/ {print int($2/1024)}' /proc/meminfo)
if [ "$mem_mb" -lt 3500 ] && ! swapon --show --noheadings | grep -q .; then
  fallocate -l 2G /swapfile
  chmod 600 /swapfile
  mkswap /swapfile >/dev/null
  swapon /swapfile
  grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
  sysctl -q vm.swappiness=10
  echo 'vm.swappiness=10' > /etc/sysctl.d/99-guestfold-swap.conf
  echo "    added a 2 GB swap file (${mem_mb} MB RAM)"
else
  echo "    not needed (${mem_mb} MB RAM, or swap already on)"
fi

echo "==> Firewall"
# Only these three. Postgres (5432) and Redis (6379) are deliberately
# absent: docker-compose.prod.yml publishes no ports for them, and the
# firewall is the second layer in case someone later adds one.
ufw allow OpenSSH
ufw allow 80/tcp
ufw allow 443/tcp
ufw --force enable

echo "==> Unattended security updates"
dpkg-reconfigure -f noninteractive unattended-upgrades

echo "==> Application directory"
install -d -o "$DEPLOY_USER" -g "$DEPLOY_USER" /opt/hospitalityos

cat <<EOF

Bootstrap complete.

WARNING: Docker publishes ports by writing iptables rules that BYPASS ufw.
A container started with "-p 5432:5432" is reachable from the internet even
though ufw does not list it. The production compose file publishes only
80 and 443 for exactly this reason - check any change to it.

Next, as ${DEPLOY_USER}:

  git clone https://github.com/AnimythStudiosDigital/HospitalityOS.git /opt/hospitalityos
  cd /opt/hospitalityos
  cp .env.prod.example .env.prod && chmod 600 .env.prod
  nano .env.prod
  make deploy-check
  ./infra/scripts/deploy.sh

Point an A record for your domain at this server BEFORE deploying;
Let's Encrypt verifies over HTTP and fails without it.
EOF
