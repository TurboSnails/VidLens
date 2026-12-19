#!/usr/bin/env bash
# 本机巡检：在一份干净的 main 克隆里跑真实平台巡检测试，失败时发系统通知并开 GitHub issue。
#
# 由 launchd 通过 bootstrap.sh 调用（bootstrap 负责把克隆更新到 origin/main 再 exec 本脚本），
# 当前目录即巡检用克隆。安装与手动运行见 scripts/canary/install-local-canary.sh。
#
# 环境变量：
#   VIDLENS_CANARY_GH_REPO   报告 issue 的仓库（owner/name），安装时写入
#   VIDLENS_CANARY_LOG_DIR   日志目录，默认 ~/Library/Logs/vidlens-canary
#   VIDLENS_CANARY_DRY_RUN=1 只打印将执行的 gh 写操作 / 通知命令，不真正执行（测试用）
#   VIDLENS_CANARY_FORCE_FAIL=1 跳过测试直接按失败处理（测试告警流程用）
set -uo pipefail

LOG_DIR="${VIDLENS_CANARY_LOG_DIR:-$HOME/Library/Logs/vidlens-canary}"
GH_REPO="${VIDLENS_CANARY_GH_REPO:?需要 VIDLENS_CANARY_GH_REPO}"
TITLE="本机巡检失败：真实平台下载链路异常"
KEEP_LOGS=30

mkdir -p "$LOG_DIR"
LOG="$LOG_DIR/$(date +%Y%m%d-%H%M%S).log"
COMMIT="$(git rev-parse --short HEAD 2>/dev/null || echo unknown)"

run() {
  if [ "${VIDLENS_CANARY_DRY_RUN:-}" = "1" ]; then
    printf '[dry-run]'; printf ' «%s»' "$@"; printf '\n'
  else
    "$@"
  fi
}

# 文本作为参数传入，不拼进 AppleScript 源码，避免引号 / 反斜杠破坏脚本
notify() {
  run osascript -e 'on run argv' -e 'display notification (item 1 of argv) with title "VidLens 本机巡检"' -e 'end run' "$1"
}

{
  echo "== VidLens 本机巡检 $(date '+%F %T')，main@$COMMIT"
  if [ "${VIDLENS_CANARY_FORCE_FAIL:-}" = "1" ]; then
    echo "VIDLENS_CANARY_FORCE_FAIL=1：跳过测试，按失败处理"
    false
  else
    uv sync --locked --quiet &&
      VIDLENS_CANARY_STRICT_YOUTUBE=1 VIDLENS_CANARY_STRICT_BILIBILI=1 uv run pytest -m "network or slow" tests/canary -v -rs -p no:cacheprovider
  fi
} >"$LOG" 2>&1
status=$?

# 只保留最近 KEEP_LOGS 份日志
# shellcheck disable=SC2012 # 文件名是时间戳
ls -1t "$LOG_DIR"/*.log 2>/dev/null | tail -n +$((KEEP_LOGS + 1)) | while read -r old; do rm -f "$old"; done

# 只读查询，dry-run 时也真实执行，以便演练与真实行为一致（只有写操作走 run）
existing="$(gh issue list -R "$GH_REPO" --state open --search "in:title \"$TITLE\"" \
  --json number --jq '.[0].number // empty' 2>>"$LOG")"

if [ "$status" -eq 0 ]; then
  echo "== 通过" >>"$LOG"
  if [ -n "$existing" ]; then
    run gh issue comment "$existing" -R "$GH_REPO" --body "本机巡检已恢复正常（main@${COMMIT}，$(date '+%F %T')）。"
    run gh issue close "$existing" -R "$GH_REPO"
  fi
  exit 0
fi

echo "== 失败（退出码 ${status}）" >>"$LOG"
summary="$(grep -E '^(tests/.*(FAILED|ERROR|SKIPPED)|FAILED |ERROR |E  +[A-Za-z]|=+ .* in )' "$LOG" | tail -n 40)"
body="本机巡检失败（main@${COMMIT}，$(date '+%F %T')，退出码 ${status}）。

\`\`\`
${summary:-（无测试输出，可能是 uv sync 或 git 更新失败，见本机日志）}
\`\`\`

完整日志在巡检所在 Mac 的 \`$LOG\`。常见原因：平台改版导致 yt-dlp 失效（合并 yt-dlp 升级 PR）、YouTube 人机验证、样例视频被删除。"

notify "巡检失败，详见 $LOG"
if [ -n "$existing" ]; then
  run gh issue comment "$existing" -R "$GH_REPO" --body "$body"
else
  run gh issue create -R "$GH_REPO" --title "$TITLE" --body "$body"
fi
exit "$status"
