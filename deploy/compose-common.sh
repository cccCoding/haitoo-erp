#!/bin/sh
# 固定部署目标，避免遗漏参数创建另一套容器和数据库。
set -eu

compose_root=$(CDPATH= cd "$(dirname "$0")/.." && pwd -P)
case "${1-}" in
  local)
    compose_env_file=.env.local
    compose_project=haitoo-test
    compose_overlay=docker-compose.local.yml
    compose_entry=local.sh
    ;;
  tencent)
    compose_env_file=.env
    compose_project=haitorok
    compose_overlay=docker-compose.tencent.yml
    compose_entry=tencent.sh
    ;;
  *)
    printf '%s\n' '请通过 deploy/local.sh 或 deploy/tencent.sh 调用。' >&2
    exit 2
    ;;
esac
shift

if [ "$#" -eq 0 ] || [ "$1" = '--help' ]; then
  printf '用法：./deploy/%s <Compose 子命令> [参数]\n' "$compose_entry"
  printf '%s\n' 'sync-migrate：只读核对版本并刷新未运行的迁移容器；migrate：在已有数据库执行正式迁移。'
  printf '固定环境：%s；项目：%s；配置：docker-compose.yml + %s\n' \
    "$compose_env_file" "$compose_project" "$compose_overlay"
  exit 0
fi
case "$1" in
  -*)
    printf '%s\n' '请直接填写 Compose 子命令，例如 up、build、ps、logs、exec。' >&2
    exit 2
    ;;
esac

compose_command=$1
for compose_arg in "$@"; do
  # logs -f 是跟随日志，不是覆盖 Compose 文件。
  if [ "$compose_command" = logs ] && [ "$compose_arg" = '-f' ]; then
    continue
  fi
  case "$compose_arg" in
    --env-file|--env-file=*|--project-name|--project-name=*|-p*|\
    --file|--file=*|-f*|--project-directory|--project-directory=*|\
    --profile|--profile=*)
      printf '环境参数由脚本固定，禁止覆盖：%s\n' "$compose_arg" >&2
      exit 2
      ;;
  esac
done

cd "$compose_root"
for compose_required in "$compose_env_file" docker-compose.yml "$compose_overlay"; do
  if [ ! -f "$compose_required" ]; then
    printf '缺少文件：%s/%s；已停止，未调用 Docker。\n' "$compose_root" "$compose_required" >&2
    exit 2
  fi
done

unset COMPOSE_FILE COMPOSE_PROJECT_NAME COMPOSE_PROFILES COMPOSE_ENV_FILES
printf '部署目标：%s；环境文件：%s；配置：docker-compose.yml + %s\n' \
  "$compose_project" "$compose_env_file" "$compose_overlay" >&2
invoke_compose() {
  set -- docker compose --env-file "$compose_env_file" -p "$compose_project" \
    -f docker-compose.yml -f "$compose_overlay" "$@"
  case "$compose_command" in
    migrate|sync-migrate) "$@" ;;
    *) exec "$@" ;;
  esac
}

require_idle_migration() {
  running=$(invoke_compose ps --status running -q migrate)
  if [ -n "$running" ]; then
    echo '已有迁移正在运行，停止本次操作。' >&2
    exit 1
  fi
}

# 兼容旧发布命令。显式指定容器内命令的 run（如版本查询）仍按原样执行。
if [ "$#" -eq 3 ] && [ "$1" = run ] && [ "$2" = --rm ] && [ "$3" = migrate ]; then
  echo '请改用 migrate；将仅更新正式迁移容器，要求数据库已初始化且正在运行。' >&2
  set -- migrate
  compose_command=migrate
fi

case "$1" in
  sync-migrate|migrate)
    [ "$#" -eq 1 ] || { echo '迁移命令不接受附加参数。' >&2; exit 2; }
    # 腾讯云上串行化检查、构建和替换，防止两个发布进程互相覆盖。
    if [ "$compose_entry" = tencent.sh ]; then
      exec 9<"$compose_overlay"
      flock -n 9 || { echo '无法取得腾讯云迁移部署锁。' >&2; exit 1; }
    fi
    export COMPOSE_REMOVE_ORPHANS=false
    require_idle_migration
    invoke_compose build migrate
    if [ "$1" = sync-migrate ]; then
      # 不能调用 db_migrate：即使版本已一致，它也会写入系统默认配置。
      check_revision='from app.database import engine
from app.schema_version import schema_heads
with engine.connect() as connection:
    current, expected = schema_heads(connection)
    if len(expected) != 1 or current != expected:
        raise SystemExit(f"拒绝同步：数据库 {sorted(current)}，镜像 {sorted(expected)}")
    print(next(iter(current)))'
      api_revision=$(invoke_compose exec -T api python -c "$check_revision")
      image_revision=$(invoke_compose run --rm --no-deps -T migrate python -c "$check_revision")
      if [ -z "$api_revision" ] || [ "$api_revision" != "$image_revision" ]; then
        printf '拒绝同步：API %s，迁移镜像 %s\n' "$api_revision" "$image_revision" >&2
        exit 1
      fi
      require_idle_migration
      invoke_compose up --no-deps --no-build --force-recreate --no-start migrate
      printf '已同步 migrate，版本 %s，未启动迁移。\n' "$image_revision"
    else
      require_idle_migration
      invoke_compose up --no-deps --no-build --force-recreate --exit-code-from migrate migrate
    fi
    ;;
  *)
    invoke_compose "$@"
    ;;
esac
