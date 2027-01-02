#!/bin/sh
# 外部 watchdog：Docker 不会因为 healthcheck=unhealthy 自动重启容器。
# 轮询指定容器的 Health.Status，unhealthy 即 docker restart（配合 worker 存活心跳）。
# 依赖：容器内挂载 /var/run/docker.sock（读写）与 docker CLI。
set -eu

INTERVAL="${WATCHDOG_INTERVAL_SECONDS:-15}"
CONTAINERS="${WATCHDOG_CONTAINERS:-stock-analyze-worker-1}"

log() {
  echo "[watchdog] $(date -u +%Y-%m-%dT%H:%M:%SZ) $*"
}

log "start interval=${INTERVAL}s containers=${CONTAINERS}"
while true; do
  for name in $CONTAINERS; do
    status="$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$name" 2>/dev/null || echo missing)"
    if [ "$status" = "unhealthy" ]; then
      log "$name unhealthy -> docker restart"
      docker restart "$name" >/dev/null 2>&1 || log "$name restart failed"
    fi
  done
  sleep "$INTERVAL"
done
