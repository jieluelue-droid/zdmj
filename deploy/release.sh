#!/usr/bin/env bash
set -Eeuo pipefail

revision=${1:?请提供完整 Git SHA}
[[ "$revision" =~ ^[0-9a-f]{40}$ ]] || { echo "提交号须为 40 位十六进制" >&2; exit 2; }
cd "$(git rev-parse --show-toplevel)"
release_env=${RELEASE_ENV_FILE:-/etc/zdmj/production.env}
release_branch=${RELEASE_BRANCH:-feature/job-assistant-demo}
git check-ref-format --branch "$release_branch" >/dev/null
export APP_REVISION="$revision"

# 同一部署检出顺序执行，覆盖手工发布与 Actions 同时请求的情形。
exec 9>"$(git rev-parse --git-path zdmj-release.lock)"
flock -x 9

# 比较部署分支的远端实际提交，过期任务在切换业务前退出。
is_current_revision() {
    local tracking_ref="refs/remotes/origin/$release_branch"
    git fetch --quiet origin "refs/heads/$release_branch:$tracking_ref" || return 2
    [[ "$(git rev-parse "$tracking_ref")" == "$revision" ]]
}

# 单独分辨连接故障与版本过期；前者应让工作流失败。
require_current_revision() {
    local status=0
    is_current_revision || status=$?
    if (( status == 1 )); then
        echo "release_skipped"
        exit 0
    fi
    return "$status"
}

require_current_revision
git checkout --quiet --detach "$revision"
[[ "$(git rev-parse HEAD)" == "$revision" ]]
compose=(docker compose --env-file "$release_env" -f compose.prod.yaml)
"${compose[@]}" config --quiet
"${compose[@]}" build web
require_current_revision
"${compose[@]}" up --wait -d db
"${compose[@]}" run --rm --no-deps web python -m app.migrate

# 仅首次导入已核实的交付数据；后续发布复用数据库与已有索引。
"${compose[@]}" run -T --rm --no-deps web python - <<'PY'
import json
from pathlib import Path
from app.db import connect
from app.jobs.store import import_snapshot

with connect() as db:
    if not db.execute("SELECT EXISTS (SELECT 1 FROM jobs)").fetchone()[0]:
        snapshot = json.loads(Path("delivery/jobs.json").read_text(encoding="utf-8-sig"))
        import_snapshot(db, snapshot)
PY
"${compose[@]}" run --rm --no-deps web python -m app.jobs.search index
require_current_revision
"${compose[@]}" up --wait -d --no-build
# Caddyfile 是绑定挂载；显式 reload 使配置更新在已有代理上生效。
"${compose[@]}" exec -T proxy caddy reload --config /etc/caddy/Caddyfile --adapter caddyfile
# Compose 已等待服务健康；从 Docker 核实本次运行镜像的完整 Git 版本。
web_container=$("${compose[@]}" ps -q web)
actual=$(docker inspect --format '{{.Config.Image}} {{.State.Health.Status}}' "$web_container")
[[ "$actual" == "zdmj-web:$revision healthy" ]]
echo "release_ready=$revision"
