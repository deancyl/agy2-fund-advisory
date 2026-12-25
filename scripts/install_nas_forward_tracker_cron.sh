#!/usr/bin/env sh
# =============================================================================
# AGY2 NAS Linux / Docker (agy2wind) 每日早盘前 06:30 无人值守前向 OOS 追踪安装脚本
# =============================================================================
# 特性：
#   - 自动识别运行环境：在 Docker 容器内直接配置本地 crontab，在 NAS 宿主机则通过
#     `docker exec <container>` 调度 agy2wind 容器（默认 06:30 CST，周二至周六 2-6，
#     避开 GitHub Actions 22:15~03:00 的 data-latest 发布窗口，确保完整拉取基金+基准指数）。
#   - 幂等写入（标记块防重复），支持 --install / --status / --uninstall / --run-now。
#   - 支持 --include-private-audit 同步留存本地私有组合前向哈希链快照。
#   - 支持 --record-private-ledgers 同步静默留存全部实盘账本四维回检快照。
#   - 日志自动落盘 data/cache/nas_forward_tracker.log（>2MB 自动截断防占满 NAS 磁盘）。
#
# 快速用法：
#   sh scripts/install_nas_forward_tracker_cron.sh --install
#   sh scripts/install_nas_forward_tracker_cron.sh --install --container agy2wind --include-private-audit --record-private-ledgers
#   sh scripts/install_nas_forward_tracker_cron.sh --status
#   sh scripts/install_nas_forward_tracker_cron.sh --run-now
#   sh scripts/install_nas_forward_tracker_cron.sh --uninstall
# =============================================================================

set -eu

ACTION="install"
CONTAINER_NAME="agy2wind"
CRON_EXPR="30 6 * * 2-6"
REPO_DIR="/app"
PYTHON_BIN="python3"
INCLUDE_PRIVATE=0
RECORD_PRIVATE_LEDGERS=0

while [ "$#" -gt 0 ]; do
    case "$1" in
        --install) ACTION="install" ;;
        --status) ACTION="status" ;;
        --uninstall) ACTION="uninstall" ;;
        --run-now) ACTION="run-now" ;;
        --container) CONTAINER_NAME="$2"; shift ;;
        --time|--cron) CRON_EXPR="$2"; shift ;;
        --repo-dir) REPO_DIR="$2"; shift ;;
        --python) PYTHON_BIN="$2"; shift ;;
        --include-private-audit) INCLUDE_PRIVATE=1 ;;
        --record-private-ledgers) RECORD_PRIVATE_LEDGERS=1 ;;
        -h|--help)
            sed -n '2,23p' "$0"
            exit 0
            ;;
        *)
            echo "[ERR] Unknown argument: $1" >&2
            exit 2
            ;;
    esac
    shift
done

MARKER_BEGIN="# >>> AGY2_DAILY_FORWARD_TRACKER >>>"
MARKER_END="# <<< AGY2_DAILY_FORWARD_TRACKER <<<"

EXTRA_FLAG=""
if [ "$INCLUDE_PRIVATE" -eq 1 ]; then
    EXTRA_FLAG="$EXTRA_FLAG --include-private-audit"
fi
if [ "$RECORD_PRIVATE_LEDGERS" -eq 1 ]; then
    EXTRA_FLAG="$EXTRA_FLAG --record-private-ledgers"
fi

# Detect whether we are running inside the container or on the NAS host
IN_CONTAINER=0
if [ -f "/.dockerenv" ] || grep -qaE '(docker|kubepods|containerd)' /proc/1/cgroup 2>/dev/null; then
    IN_CONTAINER=1
fi

if [ "$IN_CONTAINER" -eq 1 ]; then
    # Resolve actual repo root if script sits inside repo/scripts/
    SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
    CANDIDATE_ROOT="$(dirname "$SCRIPT_DIR")"
    if [ -f "$CANDIDATE_ROOT/scripts/run_daily_forward_tracker.py" ]; then
        REPO_DIR="$CANDIDATE_ROOT"
    fi
    LOG_PATH="$REPO_DIR/data/cache/nas_forward_tracker.log"
    TRACKER_CMD="TZ=Asia/Shanghai $PYTHON_BIN $REPO_DIR/scripts/run_daily_forward_tracker.py --mode local-verify$EXTRA_FLAG"
    CRON_LINE="$CRON_EXPR mkdir -p $REPO_DIR/data/cache && [ -f $LOG_PATH ] && [ \$(wc -c < $LOG_PATH) -gt 2097152 ] && tail -c 524288 $LOG_PATH > $LOG_PATH.tmp && mv $LOG_PATH.tmp $LOG_PATH; $TRACKER_CMD >> $LOG_PATH 2>&1"
else
    TRACKER_CMD="docker exec -e TZ=Asia/Shanghai $CONTAINER_NAME $PYTHON_BIN $REPO_DIR/scripts/run_daily_forward_tracker.py --mode local-verify$EXTRA_FLAG"
    HOST_PATH_PREFIX="PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin; export PATH;"
    INNER_LOG_CMD="mkdir -p $REPO_DIR/data/cache && ([ -f $REPO_DIR/data/cache/nas_forward_tracker.log ] && [ \$(wc -c < $REPO_DIR/data/cache/nas_forward_tracker.log) -gt 2097152 ] && tail -c 524288 $REPO_DIR/data/cache/nas_forward_tracker.log > $REPO_DIR/data/cache/nas_forward_tracker.log.tmp && mv $REPO_DIR/data/cache/nas_forward_tracker.log.tmp $REPO_DIR/data/cache/nas_forward_tracker.log || true) && $PYTHON_BIN $REPO_DIR/scripts/run_daily_forward_tracker.py --mode local-verify$EXTRA_FLAG >> $REPO_DIR/data/cache/nas_forward_tracker.log 2>&1"
    CRON_LINE="$CRON_EXPR $HOST_PATH_PREFIX docker ps --format '{{.Names}}' | grep -qx '$CONTAINER_NAME' && docker exec -e TZ=Asia/Shanghai $CONTAINER_NAME sh -c '$INNER_LOG_CMD' || true"
fi

if [ "$ACTION" = "run-now" ]; then
    echo "[INFO] Running AGY2 forward tracker immediately (in_container=$IN_CONTAINER)..."
    sh -c "$TRACKER_CMD"
    exit $?
fi

if ! command -v crontab >/dev/null 2>&1; then
    echo "[WARN] 'crontab' command not found in this environment."
    echo "[INFO] Add the following line to your NAS Task Scheduler (e.g. Synology/QNAP/Unraid) or host /etc/crontab:"
    echo "-----------------------------------------------------------------------------"
    echo "$CRON_LINE"
    echo "-----------------------------------------------------------------------------"
    exit 0
fi

EXISTING_CRON="$(crontab -l 2>/dev/null || true)"

if [ "$ACTION" = "status" ]; then
    printf '%s\n' "$EXISTING_CRON" | awk -v b="$MARKER_BEGIN" -v e="$MARKER_END" '
        $0 == b { show=1 }
        show { print }
        $0 == e { show=0 }
    '
    if ! printf '%s\n' "$EXISTING_CRON" | grep -Fq "$MARKER_BEGIN"; then
        echo "[INFO] AGY2_DAILY_FORWARD_TRACKER is not currently installed in crontab."
    fi
    exit 0
fi

CLEANED_CRON="$(printf '%s\n' "$EXISTING_CRON" | awk -v b="$MARKER_BEGIN" -v e="$MARKER_END" '
    $0 == b { skip=1; next }
    $0 == e { skip=0; next }
    !skip { print }
')"

if [ "$ACTION" = "uninstall" ]; then
    printf '%s\n' "$CLEANED_CRON" | crontab -
    echo "[OK] Removed AGY2_DAILY_FORWARD_TRACKER from crontab."
    exit 0
fi

# Install idempotently
{
    printf '%s\n' "$CLEANED_CRON"
    printf '%s\n' "$MARKER_BEGIN"
    printf '%s\n' "$CRON_LINE"
    printf '%s\n' "$MARKER_END"
} | awk 'NF || prev_nf { print } { prev_nf = NF }' | crontab -

echo "[OK] Installed AGY2_DAILY_FORWARD_TRACKER into crontab (schedule: $CRON_EXPR, in_container=$IN_CONTAINER)."
echo "     Entry: $CRON_LINE"
echo "     Verify anytime: sh scripts/install_nas_forward_tracker_cron.sh --status"
