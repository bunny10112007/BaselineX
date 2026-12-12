#!/usr/bin/env bash
# Run as root only inside the dedicated BaseLineXRunner WSL distribution.
set -euo pipefail
if [ "$(id -u)" != 0 ] || [ "${WSL_DISTRO_NAME:-}" != BaseLineXRunner ]; then
  echo 'Run this as root inside the dedicated BaseLineXRunner distribution.' >&2
  exit 1
fi
export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y ca-certificates curl gnupg git python3 python3-venv
install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
chmod a+r /etc/apt/keyrings/docker.asc
. /etc/os-release
printf 'deb [arch=%s signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu %s stable\n' "$(dpkg --print-architecture)" "$VERSION_CODENAME" > /etc/apt/sources.list.d/docker.list
curl -fsSL https://gvisor.dev/archive.key | gpg --dearmor --yes -o /etc/apt/keyrings/gvisor.gpg
printf 'deb [arch=%s signed-by=/etc/apt/keyrings/gvisor.gpg] https://storage.googleapis.com/gvisor/releases release main\n' "$(dpkg --print-architecture)" > /etc/apt/sources.list.d/gvisor.list
apt-get update
apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin runsc
runsc install
systemctl enable --now docker
systemctl restart docker
if ! id baselinex-runner >/dev/null 2>&1; then
  useradd --system --create-home --home-dir /var/lib/baselinex-runner --shell /usr/sbin/nologin baselinex-runner
fi
usermod -aG docker baselinex-runner
docker run --rm --runtime=runsc --network=none hello-world
echo 'Docker and gVisor installed. Gateway and tunnel still need configuration.'
