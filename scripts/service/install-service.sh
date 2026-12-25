#!/usr/bin/env bash
# 把 VidLens 安装为本机常驻服务（macOS launchd）：登录后自动运行，异常退出自动重启。
#
#   scripts/service/install-service.sh install    # 安装并立即启动
#   scripts/service/install-service.sh restart    # 重启（同时更新到最新 origin/main）
#   scripts/service/install-service.sh status     # 查看运行状态与健康检查
#   scripts/service/install-service.sh logs [-f]  # 查看最近日志（-f 持续跟踪）
#   scripts/service/install-service.sh uninstall  # 卸载（保留代码克隆、任务数据与配置文件）
#
# 服务运行在独立克隆里，每次启动先更新到 origin/main，不动你的工作目录与分支。
# 凭据：先在终端执行 `ant auth login`；或把 ANTHROPIC_API_KEY 写进配置文件（见 install 输出）。
set -euo pipefail

LABEL="com.vidlens.service"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
HOME_DIR="$HOME/Library/Application Support/vidlens"
CLONE="$HOME_DIR/app"
DATA_DIR="$HOME_DIR/data"
ENV_FILE="$HOME_DIR/env"
BOOTSTRAP="$HOME_DIR/bootstrap.sh"
LOG_DIR="$HOME/Library/Logs/vidlens"
LOG_FILE="$LOG_DIR/service.log"
DOMAIN="gui/$(id -u)"
TOOLS=(git uv node ffmpeg ffprobe)

repo_root() { git -C "$(dirname "$0")" rev-parse --show-toplevel; }

need() { command -v "$1" >/dev/null || { echo "缺少 $1，请先安装" >&2; exit 1; }; }

loaded() { launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1; }

# bootout 是异步的：等旧服务真正卸载（最多约 15 秒），否则紧接着的 bootstrap 会失败
unload() {
  launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
  local i
  for i in $(seq 1 30); do
    loaded || return 0
    sleep 0.5
  done
  echo "旧服务仍未卸载完成，请稍后重试" >&2
  exit 1
}

load() {
  local i
  for i in 1 2 3 4 5; do
    launchctl bootstrap "$DOMAIN" "$PLIST" 2>/dev/null && return 0
    sleep 1
  done
  launchctl bootstrap "$DOMAIN" "$PLIST"
}

# 配置文件里的端口（未设置时 8765）；在子 shell 中读取，不污染当前环境
# shellcheck disable=SC1090
port() { ( [ -f "$ENV_FILE" ] && { set -a; . "$ENV_FILE"; set +a; }; echo "${VIDLENS_PORT:-8765}" ); }

write_env_template() {
  [ -e "$ENV_FILE" ] && return 0
  (
    umask 077
    cat >"$ENV_FILE" <<'EOF'
# VidLens 常驻服务配置（只在本机，权限 600，不在仓库里）。修改后执行 install-service.sh restart。
#
# Claude 凭据：推荐在终端执行 `ant auth login`，无需在这里填写。
# 如改用 API key，去掉下一行的 # 并填入：
# ANTHROPIC_API_KEY=
#
# 其他可选设置（见 README「配置」一节）：
# VIDLENS_PORT=8765
# VIDLENS_WHISPER_MODEL=small
# VIDLENS_MAX_DURATION=1800
# VIDLENS_MAX_UPLOAD_MB=2048
# VIDLENS_KEEP_VIDEO=0
# VIDLENS_DATA_DIR=   # 默认 ~/Library/Application Support/vidlens/data
#
# 远程访问设置（由 remote-access.sh on 自动写入，勿手动修改）：
# VIDLENS_REMOTE_PORT=8775
# VIDLENS_REMOTE_HOST=
# VIDLENS_REMOTE_USERS=
EOF
  )
  chmod 600 "$ENV_FILE"
}

install() {
  [ "$(uname)" = "Darwin" ] || { echo "只支持 macOS" >&2; exit 1; }
  for t in "${TOOLS[@]}"; do need "$t"; done

  local root url path_dirs p
  root="$(repo_root)"
  url="$(git -C "$root" remote get-url origin)"
  # launchd 只有最小 PATH：记下各工具所在目录
  path_dirs="$(for t in "${TOOLS[@]}"; do dirname "$(command -v "$t")"; done | awk '!seen[$0]++' | paste -sd: -):/usr/bin:/bin:/usr/sbin:/sbin"

  mkdir -p "$HOME_DIR" "$DATA_DIR" "$LOG_DIR" "$(dirname "$PLIST")"
  if [ ! -d "$CLONE/.git" ]; then
    git clone --quiet "$url" "$CLONE"
  fi
  write_env_template

  # bootstrap：轮转日志 → 尽量更新到 origin/main（失败则沿用现有代码）→ 读取配置 → 启动服务
  cat >"$BOOTSTRAP" <<EOF
#!/bin/bash
set -uo pipefail
mkdir -p "$LOG_DIR"
if [ -f "$LOG_FILE" ] && [ "\$(stat -f %z "$LOG_FILE")" -gt 10485760 ]; then
  mv -f "$LOG_FILE" "$LOG_FILE.1"
fi
exec >>"$LOG_FILE" 2>&1
log() { echo "\$(date '+%F %T') [bootstrap] \$*"; }
cd "$CLONE" || { log "找不到代码克隆 ${CLONE}，请重新执行 install-service.sh install"; exit 1; }
export GIT_TERMINAL_PROMPT=0 GIT_HTTP_LOW_SPEED_LIMIT=1000 GIT_HTTP_LOW_SPEED_TIME=20
if git fetch --quiet origin main && git reset --quiet --hard origin/main; then
  log "已更新到 origin/main \$(git rev-parse --short HEAD)"
else
  log "更新代码失败（git fetch/reset），沿用现有代码 \$(git rev-parse --short HEAD 2>/dev/null) 启动"
fi
# 不用 set -e：配置文件有误时记录日志并照常启动，避免服务反复崩溃
if [ -f "$ENV_FILE" ]; then
  set -a
  # shellcheck disable=SC1091
  . "$ENV_FILE" || log "配置文件 $ENV_FILE 有错误，其中的设置可能未生效"
  set +a
fi
export VIDLENS_DATA_DIR="\${VIDLENS_DATA_DIR:-$DATA_DIR}"
if [ -n "\${VIDLENS_REMOTE_USERS:-}" ]; then
  log "开启防睡眠（caffeinate -s -w \$\$）"
  caffeinate -s -w \$\$ &
fi
log "启动服务，数据目录 \${VIDLENS_DATA_DIR}"
exec uv run --frozen vidlens
EOF
  chmod 700 "$BOOTSTRAP"

  # plist 里不放任何密钥：凭据来自 ant 登录信息或权限 600 的配置文件
  cat >"$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array><string>/bin/bash</string><string>$BOOTSTRAP</string></array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>30</integer>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key><string>$path_dirs</string>
    <key>LANG</key><string>en_US.UTF-8</string>
    <key>PYTHONUNBUFFERED</key><string>1</string>
  </dict>
  <key>StandardOutPath</key><string>$LOG_DIR/launchd.log</string>
  <key>StandardErrorPath</key><string>$LOG_DIR/launchd.log</string>
</dict>
</plist>
EOF
  plutil -lint -s "$PLIST"

  p="$(port)"
  unload
  if lsof -nP -iTCP:"$p" -sTCP:LISTEN >/dev/null 2>&1; then
    echo "注意：端口 $p 已被其他进程占用（可能是手动启动的 uv run vidlens），请先结束它，服务会在 30 秒内自动重试。" >&2
  fi
  load
  echo "已安装并启动：http://127.0.0.1:$p （首次启动需安装依赖，约 1 分钟）"
  echo "代码克隆 $CLONE"
  echo "任务数据 $DATA_DIR"
  echo "配置文件 $ENV_FILE"
  echo "日志     $LOG_FILE"
  echo "查看状态：$0 status"
}

uninstall() {
  if [ -f "$ENV_FILE" ] && grep -qE '^VIDLENS_REMOTE_USERS=' "$ENV_FILE" 2>/dev/null; then
    echo "提示：检测到已开启远程访问，建议先执行 remote-access.sh off 关闭后再卸载。" >&2
  fi
  unload
  rm -f "$PLIST"
  echo "已卸载。代码克隆、任务数据与配置文件保留在 ${HOME_DIR}，日志在 ${LOG_DIR}（可手动删除）"
}

restart() {
  loaded || { echo "服务未安装，请先执行 $0 install" >&2; exit 1; }
  launchctl kickstart -k "$DOMAIN/$LABEL"
  echo "已重启（会先更新到最新 origin/main），稍后用 \"$0 status\" 查看"
}

status() {
  if ! loaded; then
    echo "未安装"
    return 0
  fi
  launchctl print "$DOMAIN/$LABEL" | grep -E $'^\t(state|pid|last exit code|runs) ' || true
  local p health
  p="$(port)"
  if health="$(curl -fsS --max-time 3 "http://127.0.0.1:$p/api/health" 2>/dev/null)"; then
    echo "健康检查 http://127.0.0.1:$p ：$health"
  else
    echo "健康检查 http://127.0.0.1:$p ：无响应（可能仍在启动，见 $0 logs）"
  fi
}

logs() {
  # launchd.log 只记录 bootstrap 接管输出之前的错误，平时为空
  if [ -s "$LOG_DIR/launchd.log" ]; then
    echo "== $LOG_DIR/launchd.log（启动早期错误）=="
    tail -n 20 "$LOG_DIR/launchd.log"
    echo "== $LOG_FILE =="
  fi
  if [ "${1:-}" = "-f" ]; then
    tail -n 50 -F "$LOG_FILE"   # -F：文件尚未生成或被轮转时继续等待
  else
    tail -n 50 "$LOG_FILE" 2>/dev/null || echo "暂无日志：$LOG_FILE"
  fi
}

case "${1:-}" in
  install) install ;;
  uninstall) uninstall ;;
  restart) restart ;;
  status) status ;;
  logs) logs "${2:-}" ;;
  *) sed -n '2,11p' "$0"; exit 2 ;;
esac
