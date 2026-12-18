#!/usr/bin/env bash
# 安装 / 卸载 / 手动运行本机定时巡检（macOS launchd）。
#
#   scripts/canary/install-local-canary.sh install   # 安装：每周一 10:30 运行
#   scripts/canary/install-local-canary.sh run       # 立即运行一次（通过 launchd）
#   scripts/canary/install-local-canary.sh status    # 查看状态与最近日志
#   scripts/canary/install-local-canary.sh uninstall # 卸载（保留日志与克隆）
#
# 可选环境变量（install 时生效）：
#   VIDLENS_CANARY_WEEKDAY（0=周日…6=周六，默认 1） VIDLENS_CANARY_HOUR（默认 10） VIDLENS_CANARY_MINUTE（默认 30）
set -euo pipefail

LABEL="com.vidlens.canary"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
HOME_DIR="$HOME/Library/Application Support/vidlens-canary"
CLONE="$HOME_DIR/repo"
BOOTSTRAP="$HOME_DIR/bootstrap.sh"
LOG_DIR="$HOME/Library/Logs/vidlens-canary"
DOMAIN="gui/$(id -u)"

repo_root() { git -C "$(dirname "$0")" rev-parse --show-toplevel; }

need() { command -v "$1" >/dev/null || { echo "缺少 $1，请先安装" >&2; exit 1; }; }

install() {
  [ "$(uname)" = "Darwin" ] || { echo "只支持 macOS" >&2; exit 1; }
  for t in git uv gh node ffmpeg ffprobe; do need "$t"; done
  gh auth status >/dev/null 2>&1 || { echo "gh 未登录，请先 gh auth login" >&2; exit 1; }

  local root url gh_repo path_dirs
  root="$(repo_root)"
  url="$(git -C "$root" remote get-url origin)"
  gh_repo="$(gh repo view "$url" --json nameWithOwner --jq .nameWithOwner)"
  # launchd 只有最小 PATH：记下各工具所在目录
  path_dirs="$(for t in git uv gh node ffmpeg ffprobe; do dirname "$(command -v "$t")"; done | awk '!seen[$0]++' | paste -sd: -):/usr/bin:/bin:/usr/sbin:/sbin"

  mkdir -p "$HOME_DIR" "$LOG_DIR" "$(dirname "$PLIST")"
  if [ ! -d "$CLONE/.git" ]; then
    git clone --quiet "$url" "$CLONE"
  fi

  # bootstrap 固定不变：先把克隆更新到 origin/main，再 exec 仓库里的巡检脚本
  cat >"$BOOTSTRAP" <<EOF
#!/bin/bash
set -uo pipefail
cd "$CLONE" || exit 1
if ! { git fetch --quiet origin main && git reset --quiet --hard origin/main && git clean -qfdx -e .venv; }; then
  mkdir -p "$LOG_DIR"
  echo "\$(date '+%F %T') 更新巡检克隆失败（git fetch/reset），本次跳过" >>"$LOG_DIR/bootstrap-error.log"
  osascript -e 'display notification "更新巡检克隆失败，见 bootstrap-error.log" with title "VidLens 本机巡检"'
  exit 1
fi
exec /bin/bash scripts/canary/local-canary.sh
EOF
  chmod +x "$BOOTSTRAP"

  cat >"$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array><string>/bin/bash</string><string>$BOOTSTRAP</string></array>
  <key>StartCalendarInterval</key>
  <dict>
    <key>Weekday</key><integer>${VIDLENS_CANARY_WEEKDAY:-1}</integer>
    <key>Hour</key><integer>${VIDLENS_CANARY_HOUR:-10}</integer>
    <key>Minute</key><integer>${VIDLENS_CANARY_MINUTE:-30}</integer>
  </dict>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key><string>$path_dirs</string>
    <key>VIDLENS_CANARY_GH_REPO</key><string>$gh_repo</string>
    <key>VIDLENS_CANARY_LOG_DIR</key><string>$LOG_DIR</string>
  </dict>
  <key>StandardOutPath</key><string>$LOG_DIR/launchd.log</string>
  <key>StandardErrorPath</key><string>$LOG_DIR/launchd.log</string>
  <key>ProcessType</key><string>Background</string>
  <key>LowPriorityIO</key><true/>
</dict>
</plist>
EOF
  plutil -lint -s "$PLIST"
  launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
  launchctl bootstrap "$DOMAIN" "$PLIST"
  echo "已安装：每周 ${VIDLENS_CANARY_WEEKDAY:-1}（0=周日）${VIDLENS_CANARY_HOUR:-10}:$(printf %02d "${VIDLENS_CANARY_MINUTE:-30}") 运行；仓库 ${gh_repo}；日志 $LOG_DIR"
}

uninstall() {
  launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
  rm -f "$PLIST"
  echo "已卸载。日志保留在 ${LOG_DIR}，克隆保留在 ${HOME_DIR}（可手动删除）"
}

run_now() {
  launchctl kickstart -p "$DOMAIN/$LABEL"
  echo "已触发，约 1 分钟后用 \"$0 status\" 查看结果（日志在 ${LOG_DIR}）"
}

status() {
  launchctl print "$DOMAIN/$LABEL" 2>/dev/null | grep -E '^\s*(state|last exit code|runs) ' || echo "未安装"
  local latest
  # shellcheck disable=SC2012 # 文件名是时间戳
  latest="$(ls -1t "$LOG_DIR"/2*.log 2>/dev/null | head -1 || true)"
  [ -n "$latest" ] && { echo "最近日志：$latest"; tail -n 5 "$latest"; }
}

case "${1:-}" in
  install) install ;;
  uninstall) uninstall ;;
  run) run_now ;;
  status) status ;;
  *) sed -n '2,12p' "$0"; exit 2 ;;
esac
