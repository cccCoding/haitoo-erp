#!/bin/sh
# 本机测试固定入口，参数传递给 Docker Compose 子命令。
set -eu

# Docker Desktop 可将 CLI 和凭据助手安装到用户目录，终端可能还未加载该路径。
if ! command -v docker >/dev/null 2>&1 && [ -n "${HOME:-}" ] && [ -x "$HOME/.docker/bin/docker" ]; then
  export PATH="$HOME/.docker/bin:${PATH:-/usr/bin:/bin:/usr/sbin:/sbin}"
fi

exec sh "$(dirname "$0")/compose-common.sh" local "$@"
