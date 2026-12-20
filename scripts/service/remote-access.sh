#!/usr/bin/env bash
# 开启 / 关闭 / 查看 VidLens 远程访问（Tailscale Serve，仅 tailnet 内可达）。
#
#   remote-access.sh on [--yes] [--user <login>]   # 开启远程访问
#   remote-access.sh off [--yes]                   # 关闭远程访问
#   remote-access.sh status                        # 查看状态
#
# macOS only。需要先安装并登录 Tailscale，以及执行 install-service.sh install。
set -euo pipefail

# --- 可覆盖路径（供测试用）---
HOME_DIR="${VIDLENS_HOME_DIR:-$HOME/Library/Application Support/vidlens}"
ENV_FILE="${HOME_DIR}/env"
BOOTSTRAP="${HOME_DIR}/bootstrap.sh"
PYTHON3="${VIDLENS_PYTHON:-/usr/bin/python3}"
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
INSTALL_SH="${VIDLENS_INSTALL_SH:-${SCRIPT_DIR}/install-service.sh}"
CURL="${VIDLENS_CURL:-curl}"
CURL_BASE_OVERRIDE="${VIDLENS_CURL_BASE:-}"
POLL_INTERVAL="${VIDLENS_POLL_INTERVAL:-5}"
POLL_MAX="${VIDLENS_POLL_MAX:-18}"

# --- 找 Tailscale 命令行 ---
TS_BIN=""
find_tailscale() {
  if [ -n "${VIDLENS_TS_BIN:-}" ]; then
    TS_BIN="${VIDLENS_TS_BIN}"
    return 0
  fi
  if command -v tailscale >/dev/null 2>&1; then
    TS_BIN="tailscale"
    return 0
  fi
  local app_ts="/Applications/Tailscale.app/Contents/MacOS/Tailscale"
  if [ -x "$app_ts" ]; then
    export TAILSCALE_BE_CLI=1
    TS_BIN="$app_ts"
    return 0
  fi
  echo "未找到 Tailscale 命令行。请安装 Tailscale（独立版或 App Store 版），并在 App 设置中启用 CLI 集成。" >&2
  exit 1
}

# --- 解析 Tailscale 状态，设置 TS_LOGIN 和 TS_DOMAIN ---
TS_LOGIN=""
TS_DOMAIN=""
parse_tailscale_status() {
  local user_override="${1:-}"
  local status_json
  status_json="$("${TS_BIN}" status --json 2>/dev/null)" || status_json=""

  local result
  result="$(TS_STATUS_JSON="${status_json}" TS_USER_OVERRIDE="${user_override}" \
    "${PYTHON3}" -I - <<'PYEOF'
import json, sys, os, re

try:
    data = json.loads(os.environ['TS_STATUS_JSON'])
except ValueError:
    sys.stderr.write('无法读取 Tailscale 状态，请确认 Tailscale 已启动并登录。\n')
    sys.exit(1)
user_override = os.environ.get('TS_USER_OVERRIDE', '')

state = data.get('BackendState', '')
if state != 'Running':
    sys.stderr.write(
        'Tailscale 未处于运行状态（当前：' + state +
        '）。请检查 Tailscale 是否已登录并连接。\n'
    )
    sys.exit(1)

if user_override:
    login = user_override
else:
    self_info = data.get('Self', {}) or {}
    user_id = str(self_info.get('UserID', ''))
    users = data.get('User', {}) or {}
    if user_id not in users:
        sys.stderr.write('无法获取当前账号信息，请用 --user <账号> 指定。\n')
        sys.exit(1)
    login = (users[user_id] or {}).get('LoginName', '')
    tags = self_info.get('Tags') or []
    if tags or login == 'tagged-devices':
        sys.stderr.write(
            '当前设备已打 tag，无法自动获取账号。请用 --user <账号> 指定。\n'
        )
        sys.exit(1)

self_info = data.get('Self', {}) or {}
dns_name = (self_info.get('DNSName', '') or '').rstrip('.').lower()
cert_domains = data.get('CertDomains') or []
if dns_name not in cert_domains:
    sys.stderr.write(
        '域名 ' + dns_name + ' 不在 CertDomains 中。\n'
        '请先在 Tailscale 管理后台启用 HTTPS 证书（Settings → DNS → HTTPS Certificates）。\n'
    )
    sys.exit(1)

domain_re = re.compile(r'^[a-z0-9.-]+$')
login_re = re.compile(r'^[A-Za-z0-9._%+@-]+$')
if not domain_re.fullmatch(dns_name):
    sys.stderr.write('域名包含非法字符：' + dns_name + '\n')
    sys.exit(1)
if not login_re.fullmatch(login):
    sys.stderr.write('账号包含非法字符：' + login + '\n')
    sys.exit(1)

print(login + '\t' + dns_name)
PYEOF
  )"

  TS_LOGIN="$(echo "${result}" | cut -f1)"
  TS_DOMAIN="$(echo "${result}" | cut -f2)"
}

# --- 检查 Tailscale Serve 443 状态 ---
# 输出：free / ours / taken
check_serve_443() {
  local remote_port="$1"
  local serve_json
  if ! serve_json="$("${TS_BIN}" serve status --json 2>/dev/null)"; then
    echo "error"
    return 0
  fi
  [ -z "${serve_json}" ] && serve_json="{}"

  RA_SERVE_JSON="${serve_json}" RA_PORT="${remote_port}" \
    "${PYTHON3}" -I - <<'PYEOF'
import json, os, sys

try:
    data = json.loads(os.environ.get('RA_SERVE_JSON', '{}')) or {}
except ValueError:
    print('error')
    sys.exit(0)

remote_port = os.environ.get('RA_PORT', '8775')
# 前台 `tailscale serve` 会话占用 443 时也算被占用
for session in (data.get('Foreground') or {}).values():
    if '443' in ((session or {}).get('TCP') or {}):
        print('taken')
        sys.exit(0)

tcp = data.get('TCP') or {}
web = data.get('Web') or {}
web_443 = {k: v for k, v in web.items() if k.endswith(':443')}
if '443' not in tcp and not web_443:
    print('free')
    sys.exit(0)

# 只有 443 上恰好一个站点、只有 "/" 一个处理器、且转发到本服务时才算「本服务」；
# 否则视为被占用，避免覆盖或撤销用户的其他配置
expected_proxy = 'http://127.0.0.1:' + remote_port
if len(web_443) == 1:
    handlers = (next(iter(web_443.values())) or {}).get('Handlers') or {}
    if list(handlers) == ['/'] and (handlers['/'] or {}).get('Proxy') == expected_proxy:
        print('ours')
        sys.exit(0)

print('taken')
PYEOF
}

# --- 读取 env 文件中的某个配置值（未注释行）---
read_env_var() {
  local key="$1"
  [ -f "${ENV_FILE}" ] || return 0
  { grep -E "^${key}=" "${ENV_FILE}" || true; } | tail -1 | sed "s/^${key}=//; s/^'//; s/'$//"
}

# --- 本机服务地址：端口取自配置文件（与 bootstrap 一致），默认 8765 ---
curl_base() {
  if [ -n "${CURL_BASE_OVERRIDE}" ]; then
    echo "${CURL_BASE_OVERRIDE}"
    return 0
  fi
  local p
  p="$(read_env_var VIDLENS_PORT)"
  case "${p}" in
    ''|*[!0-9]*) p=8765 ;;
  esac
  echo "http://127.0.0.1:${p}"
}

# --- 写入 env 文件（on 时调用）：原子替换三项配置，保留其他内容 ---
# 输出：实际使用的 VIDLENS_REMOTE_PORT 值
update_env_on() {
  local default_port="$1" host="$2" user="$3"
  RA_ENV_FILE="${ENV_FILE}" RA_PORT="${default_port}" RA_HOST="${host}" RA_USER="${user}" \
    "${PYTHON3}" -I - <<'PYEOF'
import os, sys, tempfile

env_file = os.environ['RA_ENV_FILE']
default_port = os.environ['RA_PORT']
host = os.environ['RA_HOST']
user = os.environ['RA_USER'].lower()

with open(env_file) as f:
    lines = f.readlines()

# 合并已有账号；端口用调用方传入的值
existing_port = default_port
existing_users: list[str] = []
for line in lines:
    s = line.strip()
    if s.startswith('#') or not s:
        continue
    # 端口由调用方（bash 的 read_env_var）读取并校验后传入，这里不再另读，避免两处解析不一致
    if s.startswith('VIDLENS_REMOTE_USERS='):
        val = s[len('VIDLENS_REMOTE_USERS='):].strip("'\"")
        existing_users = [u.strip().lower() for u in val.split(',') if u.strip()]

if user not in existing_users:
    existing_users.append(user)
users_str = ','.join(existing_users)

import re
if not re.fullmatch(r'[0-9]{1,5}', existing_port) or not 1 <= int(existing_port) <= 65535:
    sys.stderr.write('配置文件中的 VIDLENS_REMOTE_PORT 不合法，请修改后重试。\n')
    sys.exit(1)
if not all(re.fullmatch(r'[a-z0-9._%+@-]+', u) for u in existing_users):
    sys.stderr.write('配置文件中的 VIDLENS_REMOTE_USERS 含有不合法的账号，请修改后重试。\n')
    sys.exit(1)
if not re.fullmatch(r'[a-z0-9.-]+', host):
    sys.stderr.write('域名不合法。\n')
    sys.exit(1)

new_vals = {
    'VIDLENS_REMOTE_PORT': existing_port,
    'VIDLENS_REMOTE_HOST': host,
    'VIDLENS_REMOTE_USERS': users_str,
}

new_lines: list[str] = []
replaced: set[str] = set()
for line in lines:
    s = line.strip()
    if not s.startswith('#') and s:
        matched = False
        for key in new_vals:
            if s.startswith(key + '='):
                new_lines.append(key + "='" + new_vals[key] + "'\n")
                replaced.add(key)
                matched = True
                break
        if not matched:
            new_lines.append(line)
    else:
        new_lines.append(line)

for key in ('VIDLENS_REMOTE_PORT', 'VIDLENS_REMOTE_HOST', 'VIDLENS_REMOTE_USERS'):
    if key not in replaced:
        new_lines.append(key + "='" + new_vals[key] + "'\n")

if os.environ.get('RA_DRY_RUN'):
    print(existing_port)
    sys.exit(0)

dir_name = os.path.dirname(env_file)
old_umask = os.umask(0o177)
try:
    fd, tmp_path = tempfile.mkstemp(dir=dir_name, prefix='.ra-tmp.')
    try:
        with os.fdopen(fd, 'w') as f:
            f.writelines(new_lines)
        os.rename(tmp_path, env_file)
    except Exception:
        try:
            os.unlink(tmp_path)
        except Exception:
            pass
        raise
finally:
    os.umask(old_umask)

print(existing_port)
PYEOF
}

# --- 写入 env 文件（off 时调用）：删除三项配置，保留其他内容 ---
update_env_off() {
  RA_ENV_FILE="${ENV_FILE}" "${PYTHON3}" -I - <<'PYEOF'
import os, sys, tempfile

env_file = os.environ['RA_ENV_FILE']

with open(env_file) as f:
    lines = f.readlines()

remove_keys = {'VIDLENS_REMOTE_PORT', 'VIDLENS_REMOTE_HOST', 'VIDLENS_REMOTE_USERS'}
new_lines: list[str] = []
for line in lines:
    s = line.strip()
    if not s.startswith('#') and s:
        skip = any(s.startswith(k + '=') for k in remove_keys)
        if not skip:
            new_lines.append(line)
    else:
        new_lines.append(line)

dir_name = os.path.dirname(env_file)
old_umask = os.umask(0o177)
try:
    fd, tmp_path = tempfile.mkstemp(dir=dir_name, prefix='.ra-tmp.')
    try:
        with os.fdopen(fd, 'w') as f:
            f.writelines(new_lines)
        os.rename(tmp_path, env_file)
    except Exception:
        try:
            os.unlink(tmp_path)
        except Exception:
            pass
        raise
finally:
    os.umask(old_umask)
PYEOF
}

# --- 检查运行中的任务数量 ---
count_running_jobs() {
  local response
  response="$("${CURL}" -fsS --max-time 5 "$(curl_base)/api/jobs" 2>/dev/null)" || { echo "0"; return 0; }
  # 用 -c 而非 heredoc，以保留 stdin 供 read -r 使用
  echo "${response}" | "${PYTHON3}" -I -c "
import json, sys
try:
    data = json.loads(sys.stdin.read())
    done = {'done', 'failed', 'cancelled'}
    running = [j for j in data.get('jobs', []) if j.get('status') not in done]
    print(len(running))
except Exception:
    print(0)
"
}

# --- 询问是否中断运行中的任务 ---
ask_if_running_jobs() {
  local yes_flag="$1"
  [ "${yes_flag}" -ne 0 ] && return 0
  local running
  running="$(count_running_jobs)"
  if [ "${running:-0}" -gt 0 ]; then
    echo "警告：当前有 ${running} 个任务正在运行，重启会中断正在运行的任务。是否继续？[y/N] " >&2
    local ans
    read -r ans || ans=""
    case "${ans}" in
      [yY]*) return 0 ;;
      *) echo "已取消。" >&2; exit 0 ;;
    esac
  fi
}

# --- 重启服务并轮询 /api/health 的 remote 字段 ---
restart_and_poll() {
  "${INSTALL_SH}" restart
  local i health remote_enabled remote_url remote_error
  for i in $(seq 1 "${POLL_MAX}"); do
    sleep "${POLL_INTERVAL}"
    health="$("${CURL}" -fsS --max-time 5 "$(curl_base)/api/health" 2>/dev/null)" || continue
    remote_enabled="$(echo "${health}" | "${PYTHON3}" -I -c \
      "import json,sys; d=json.loads(sys.stdin.read()); print(d.get('remote',{}).get('enabled',''))" \
      2>/dev/null)" || continue
    if [ "${remote_enabled}" = "True" ] || [ "${remote_enabled}" = "true" ]; then
      remote_url="$(echo "${health}" | "${PYTHON3}" -I -c \
        "import json,sys; d=json.loads(sys.stdin.read()); print(d.get('remote',{}).get('url','') or '')" \
        2>/dev/null)" || remote_url=""
      echo "远程访问已开启，在手机上打开：${remote_url}"
      return 0
    fi
    remote_error="$(echo "${health}" | "${PYTHON3}" -I -c \
      "import json,sys; d=json.loads(sys.stdin.read()); print(d.get('remote',{}).get('error','') or '')" \
      2>/dev/null)" || continue
    if [ -n "${remote_error}" ]; then
      echo "远程端口未能开启：${remote_error}" >&2
      return 1
    fi
  done
  echo "服务启动超时，请用 install-service.sh status 查看。" >&2
  return 1
}

# ===================== on =====================
cmd_on() {
  local yes_flag=0 user_override=""
  while [ $# -gt 0 ]; do
    case "$1" in
      --yes) yes_flag=1 ;;
      --user) shift; user_override="${1:-}" ;;
      *) echo "未知参数：$1" >&2; exit 2 ;;
    esac
    shift
  done

  [ "$(uname)" = "Darwin" ] || { echo "只支持 macOS" >&2; exit 1; }
  find_tailscale

  if [ ! -f "${ENV_FILE}" ]; then
    echo "配置文件不存在，请先执行 install-service.sh install。" >&2
    exit 1
  fi

  # 解析 Tailscale 状态
  parse_tailscale_status "${user_override}"

  # 获取远程端口（保留已有值，默认 8775）；必须是合法端口且与本机端口不同，
  # 否则 Serve 会把 tailnet 流量转到不校验身份的本机端口
  local remote_port local_port
  remote_port="$(read_env_var VIDLENS_REMOTE_PORT)"
  [ -z "${remote_port}" ] && remote_port="8775"
  local_port="$(read_env_var VIDLENS_PORT)"
  [ -z "${local_port}" ] && local_port="8765"
  case "${remote_port}" in
    *[!0-9]*)
      echo "配置文件中的 VIDLENS_REMOTE_PORT 不合法，请修改后重试。" >&2
      exit 1
      ;;
  esac
  if [ "${remote_port}" = "${local_port}" ]; then
    echo "远程端口 ${remote_port} 与本机端口相同，请在配置文件中修改 VIDLENS_REMOTE_PORT 后重试。" >&2
    exit 1
  fi

  # 检查 Serve 443 状态（在改动任何东西之前）
  local serve_status
  serve_status="$(check_serve_443 "${remote_port}")"
  case "${serve_status}" in
    taken)
      echo "Tailscale Serve 的 443 端口已被其他服务占用，请先处理后再执行 on。" >&2
      exit 1
      ;;
    error)
      echo "无法读取 Tailscale Serve 状态（tailscale serve status --json），未做任何改动。" >&2
      exit 1
      ;;
  esac

  # 重启会中断任务：先确认，确认前不做任何改动
  ask_if_running_jobs "${yes_flag}"

  # 先校验将要写入的配置（不落盘），再设置 Serve，Serve 成功后才写配置文件
  RA_DRY_RUN=1 update_env_on "${remote_port}" "${TS_DOMAIN}" "${TS_LOGIN}" >/dev/null
  "${TS_BIN}" serve --bg --https=443 "http://127.0.0.1:${remote_port}"

  # 写入 env 文件
  update_env_on "${remote_port}" "${TS_DOMAIN}" "${TS_LOGIN}" >/dev/null

  # 检查 bootstrap 是否含防睡眠逻辑，没有则重新生成（install 不覆盖配置文件）
  if [ ! -f "${BOOTSTRAP}" ] || ! grep -q 'caffeinate -s -w' "${BOOTSTRAP}"; then
    echo "bootstrap 不含防睡眠逻辑，重新生成..."
    "${INSTALL_SH}" install
  fi

  # 重启并轮询健康状态
  restart_and_poll
}

# ===================== off =====================
cmd_off() {
  local yes_flag=0
  while [ $# -gt 0 ]; do
    case "$1" in
      --yes) yes_flag=1 ;;
      *) echo "未知参数：$1" >&2; exit 2 ;;
    esac
    shift
  done

  [ "$(uname)" = "Darwin" ] || { echo "只支持 macOS" >&2; exit 1; }
  find_tailscale

  if [ ! -f "${ENV_FILE}" ]; then
    echo "配置文件不存在，请先执行 install-service.sh install。" >&2
    exit 1
  fi

  # 读取当前远程端口
  local remote_port
  remote_port="$(read_env_var VIDLENS_REMOTE_PORT)"
  [ -z "${remote_port}" ] && remote_port="8775"

  # 重启会中断任务：先确认，确认前不做任何改动
  ask_if_running_jobs "${yes_flag}"

  # 只在 443 指向本服务时撤销
  local serve_status
  serve_status="$(check_serve_443 "${remote_port}")"
  case "${serve_status}" in
    ours)
      "${TS_BIN}" serve --https=443 off
      ;;
    taken)
      echo "Tailscale Serve 443 未指向本服务（或还有其他配置），不撤销。" >&2
      ;;
    error)
      echo "无法读取 Tailscale Serve 状态，未做任何改动。" >&2
      exit 1
      ;;
  esac

  # 删除三项配置
  update_env_off

  # 重启服务
  "${INSTALL_SH}" restart
}

# ===================== status =====================
cmd_status() {
  find_tailscale

  echo "=== 配置 ==="
  if [ -f "${ENV_FILE}" ]; then
    local port host users
    port="$(read_env_var VIDLENS_REMOTE_PORT)"
    host="$(read_env_var VIDLENS_REMOTE_HOST)"
    users="$(read_env_var VIDLENS_REMOTE_USERS)"
    echo "VIDLENS_REMOTE_PORT: ${port:-(未设置)}"
    echo "VIDLENS_REMOTE_HOST: ${host:-(未设置)}"
    echo "VIDLENS_REMOTE_USERS: ${users:-(未设置)}"

    # 检查配置域名与当前 Tailscale 域名是否一致
    if [ -n "${host}" ]; then
      local current_domain
      current_domain="$("${TS_BIN}" status --json 2>/dev/null | "${PYTHON3}" -I -c \
        "import json,sys; d=json.loads(sys.stdin.read()); print((d.get('Self',{}).get('DNSName','') or '').rstrip('.').lower())" \
        2>/dev/null)" || current_domain=""
      if [ -n "${current_domain}" ] && [ "${host}" != "${current_domain}" ]; then
        echo "警告：配置的域名 ${host} 与当前 Tailscale 域名 ${current_domain} 不一致，请重新执行 on。" >&2
      fi
    fi
  else
    echo "配置文件不存在（服务未安装）"
  fi

  echo ""
  echo "=== Tailscale Serve 状态 ==="
  "${TS_BIN}" serve status 2>/dev/null || echo "无法获取 Serve 状态"

  echo ""
  echo "=== Tailscale Funnel 状态（应为未开启）==="
  "${TS_BIN}" funnel status 2>/dev/null || echo "无法获取 Funnel 状态"

  echo ""
  echo "=== 健康检查 remote 字段 ==="
  local health
  if health="$("${CURL}" -fsS --max-time 5 "$(curl_base)/api/health" 2>/dev/null)"; then
    echo "${health}" | "${PYTHON3}" -I -c \
      "import json,sys; d=json.loads(sys.stdin.read()); print(json.dumps(d.get('remote',{}), ensure_ascii=False, indent=2))" \
      2>/dev/null || echo "解析失败"
  else
    echo "服务未响应"
  fi
}

# ===================== main =====================
case "${1:-}" in
  on)    shift; cmd_on "$@" ;;
  off)   shift; cmd_off "$@" ;;
  status) cmd_status ;;
  *)     sed -n '2,6p' "$0"; exit 2 ;;
esac
