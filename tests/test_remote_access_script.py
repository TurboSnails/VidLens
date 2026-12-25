"""
remote-access.sh 的测试。

覆盖「远程访问开关」规范中的全部场景。
需要 macOS（脚本用 uname == Darwin 检测平台）。
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="macOS only")

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "service" / "remote-access.sh"
INSTALL_SH = Path(__file__).resolve().parents[1] / "scripts" / "service" / "install-service.sh"

# --- 预置 JSON 数据 ---

_RUNNING_STATUS = {
    "BackendState": "Running",
    "Self": {
        "UserID": 123,
        "DNSName": "myhost.example.ts.net.",
        "Tags": None,
    },
    "User": {"123": {"LoginName": "me@example.com"}},
    "CertDomains": ["myhost.example.ts.net"],
}

_NOT_RUNNING_STATUS = {
    "BackendState": "NeedsLogin",
    "Self": {},
    "User": {},
    "CertDomains": [],
}

_NO_CERT_STATUS = {
    **_RUNNING_STATUS,
    "CertDomains": [],
}

_TAGGED_STATUS = {
    **_RUNNING_STATUS,
    "Self": {**_RUNNING_STATUS["Self"], "Tags": ["tag:server"]},
}

RUNNING_STATUS_JSON = json.dumps(_RUNNING_STATUS)
NOT_RUNNING_STATUS_JSON = json.dumps(_NOT_RUNNING_STATUS)
NO_CERT_STATUS_JSON = json.dumps(_NO_CERT_STATUS)
TAGGED_STATUS_JSON = json.dumps(_TAGGED_STATUS)

# serve status: 443 free
SERVE_FREE_JSON = "{}"

# serve status: 443 → our port 8775
SERVE_OURS_JSON = json.dumps(
    {
        "TCP": {"443": {"HTTPS": True}},
        "Web": {
            "myhost.example.ts.net:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8775"}}}
        },
    }
)

# serve status: 443 → someone else
SERVE_TAKEN_JSON = json.dumps(
    {
        "TCP": {"443": {"HTTPS": True}},
        "Web": {
            "myhost.example.ts.net:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:9999"}}}
        },
    }
)

HEALTH_ENABLED_JSON = json.dumps(
    {
        "remote": {
            "enabled": True,
            "url": "https://myhost.example.ts.net",
            "error": None,
        }
    }
)

JOBS_EMPTY_JSON = json.dumps({"jobs": []})
JOBS_RUNNING_JSON = json.dumps(
    {
        "jobs": [
            {"id": "j1", "status": "transcribing"},
            {"id": "j2", "status": "done"},
        ]
    }
)

# --- helpers ---

_ENV_TEMPLATE = textwrap.dedent("""\
    # comment line 1
    # comment line 2
    ANTHROPIC_API_KEY=test-key
    VIDLENS_PORT=8765
""")


def _make_fake_tailscale(tmp: Path, args_log: Path) -> Path:
    ts = tmp / "bin" / "tailscale"
    ts.parent.mkdir(parents=True, exist_ok=True)
    ts.write_text(
        textwrap.dedent(f"""\
        #!/usr/bin/env bash
        printf '%s\\n' "$*" >> {str(args_log)!r}
        case "$*" in
          "status --json")
            echo "${{FAKE_TS_STATUS_JSON}}" ;;
          "serve status --json")
            [ -z "${{FAKE_TS_SERVE_FAIL:-}}" ] || exit 1
            if [ -n "${{FAKE_TS_SERVE_STATUS_JSON:-}}" ]; then
              printf '%s' "$FAKE_TS_SERVE_STATUS_JSON"
            else
              printf '{{}}'
            fi ;;
          "funnel status")
            echo "${{FAKE_TS_FUNNEL_STATUS:-No funnel configured.}}" ;;
          "serve --bg"*)
            exit "${{FAKE_TS_SERVE_EXIT:-0}}" ;;
          "serve --https=443 off")
            exit 0 ;;
          *)
            exit "${{FAKE_TS_DEFAULT_EXIT:-0}}" ;;
        esac
    """)
    )
    ts.chmod(0o755)
    return ts


def _make_fake_install_sh(tmp: Path, args_log: Path) -> Path:
    sh = tmp / "bin" / "install-service.sh"
    sh.parent.mkdir(parents=True, exist_ok=True)
    sh.write_text(
        textwrap.dedent(f"""\
        #!/usr/bin/env bash
        printf '%s\\n' "$*" >> {str(args_log)!r}
        exit 0
    """)
    )
    sh.chmod(0o755)
    return sh


def _make_fake_curl(tmp: Path, args_log: Path) -> Path:
    cu = tmp / "bin" / "curl"
    cu.parent.mkdir(parents=True, exist_ok=True)
    cu.write_text(
        textwrap.dedent(f"""\
        #!/usr/bin/env bash
        url="${{@: -1}}"
        printf '%s\\n' "$url" >> {str(args_log)!r}
        case "$url" in
          */api/health)
            echo "${{FAKE_CURL_HEALTH_JSON:-}}"
            [ -n "${{FAKE_CURL_HEALTH_JSON:-}}" ] || exit 7
            ;;
          */api/jobs)
            echo "${{FAKE_CURL_JOBS_JSON:-${{FAKE_JOBS_DEFAULT}}}}"
            ;;
          *)
            exit 22 ;;
        esac
    """)
    )
    cu.chmod(0o755)
    return cu


def run_script(
    tmp_path: Path,
    *args: str,
    env_content: str | None = _ENV_TEMPLATE,
    bootstrap_content: str | None = "# existing bootstrap\nexec uv run --frozen vidlens\n",
    fake_ts_status: str = RUNNING_STATUS_JSON,
    fake_ts_serve_status: str = SERVE_FREE_JSON,
    fake_ts_funnel_status: str = "No funnel configured.",
    fake_curl_health: str = HEALTH_ENABLED_JSON,
    fake_curl_jobs: str = JOBS_EMPTY_JSON,
    extra_env: dict[str, str] | None = None,
    stdin: str | None = None,
) -> tuple[subprocess.CompletedProcess[str], Path, Path, Path, Path]:
    """
    Run remote-access.sh in a sandboxed temp environment.

    Returns (result, ts_args_log, install_args_log, curl_args_log, home_dir).
    """
    home_dir = tmp_path / "home"
    home_dir.mkdir(parents=True, exist_ok=True)
    env_file = home_dir / "env"
    bootstrap = home_dir / "bootstrap.sh"

    if env_content is not None:
        env_file.write_text(env_content)
        env_file.chmod(0o600)

    if bootstrap_content is not None:
        bootstrap.write_text(bootstrap_content)
        bootstrap.chmod(0o700)

    ts_args_log = tmp_path / "ts-args.log"
    install_args_log = tmp_path / "install-args.log"
    curl_args_log = tmp_path / "curl-args.log"

    _make_fake_tailscale(tmp_path, ts_args_log)
    _make_fake_install_sh(tmp_path, install_args_log)
    _make_fake_curl(tmp_path, curl_args_log)

    env = {
        **os.environ,
        "VIDLENS_HOME_DIR": str(home_dir),
        "VIDLENS_TS_BIN": str(tmp_path / "bin" / "tailscale"),
        "VIDLENS_INSTALL_SH": str(tmp_path / "bin" / "install-service.sh"),
        "VIDLENS_PYTHON": sys.executable,
        "VIDLENS_CURL": str(tmp_path / "bin" / "curl"),
        "VIDLENS_CURL_BASE": "http://127.0.0.1:19999",
        "VIDLENS_POLL_INTERVAL": "0",
        "VIDLENS_POLL_MAX": "2",
        "FAKE_TS_STATUS_JSON": fake_ts_status,
        "FAKE_TS_SERVE_STATUS_JSON": fake_ts_serve_status,
        "FAKE_TS_FUNNEL_STATUS": fake_ts_funnel_status,
        "FAKE_CURL_HEALTH_JSON": fake_curl_health,
        "FAKE_CURL_JOBS_JSON": fake_curl_jobs,
        "FAKE_JOBS_DEFAULT": JOBS_EMPTY_JSON,
        **(extra_env or {}),
    }

    result = subprocess.run(
        ["/bin/bash", str(SCRIPT), *args],
        capture_output=True,
        text=True,
        env=env,
        input=stdin,
    )
    return result, ts_args_log, install_args_log, curl_args_log, home_dir


# =========================================================
# 开启（on）测试
# =========================================================


def test_on_basic_creates_env_vars(tmp_path: Path) -> None:
    """on 成功：env 文件新增三项配置。"""
    result, _ts, _inst, _curl, home_dir = run_script(tmp_path, "on", "--yes")
    assert result.returncode == 0, result.stderr

    content = (home_dir / "env").read_text()
    assert "VIDLENS_REMOTE_PORT='8775'" in content
    assert "VIDLENS_REMOTE_HOST='myhost.example.ts.net'" in content
    assert "VIDLENS_REMOTE_USERS='me@example.com'" in content


def test_on_other_lines_unchanged(tmp_path: Path) -> None:
    """on 保留 env 文件的其他行。"""
    env_content = "# comment\nANTHROPIC_API_KEY=sk-secret\nVIDLENS_PORT=8765\n"
    result, _ts, _inst, _curl, home_dir = run_script(
        tmp_path, "on", "--yes", env_content=env_content
    )
    assert result.returncode == 0, result.stderr

    content = (home_dir / "env").read_text()
    assert "ANTHROPIC_API_KEY=sk-secret" in content
    assert "VIDLENS_PORT=8765" in content
    assert "# comment" in content


def test_on_env_file_mode_600(tmp_path: Path) -> None:
    """on 写入后 env 文件权限为 600。"""
    result, _ts, _inst, _curl, home_dir = run_script(tmp_path, "on", "--yes")
    assert result.returncode == 0, result.stderr

    mode = stat.S_IMODE((home_dir / "env").stat().st_mode)
    assert mode == 0o600, f"Expected 0o600, got {oct(mode)}"


def test_on_serve_invoked_with_correct_args(tmp_path: Path) -> None:
    """on 以正确参数调用 tailscale serve --bg --https=443。"""
    result, ts_log, _inst, _curl, _hd = run_script(tmp_path, "on", "--yes")
    assert result.returncode == 0, result.stderr

    ts_args = ts_log.read_text()
    assert "serve --bg --https=443 http://127.0.0.1:8775" in ts_args


def test_on_prints_url(tmp_path: Path) -> None:
    """on 成功后打印手机 URL。"""
    result, _ts, _inst, _curl, _hd = run_script(tmp_path, "on", "--yes")
    assert result.returncode == 0, result.stderr
    assert "https://myhost.example.ts.net" in result.stdout


def test_on_tailscale_not_found(tmp_path: Path) -> None:
    """找不到 tailscale → 非 0 退出，env 文件不变。"""
    env_content = "ANTHROPIC_API_KEY=sk-secret\n"
    home_dir = tmp_path / "home"
    home_dir.mkdir(parents=True, exist_ok=True)
    env_file = home_dir / "env"
    env_file.write_text(env_content)
    env_file.chmod(0o600)
    # Point VIDLENS_TS_BIN at a nonexistent path so find_tailscale() fails
    env = {
        **os.environ,
        "VIDLENS_HOME_DIR": str(home_dir),
        "VIDLENS_TS_BIN": str(tmp_path / "nonexistent" / "tailscale"),
        "VIDLENS_PYTHON": sys.executable,
        "VIDLENS_CURL": "curl",
        "VIDLENS_POLL_INTERVAL": "0",
        "VIDLENS_POLL_MAX": "1",
    }
    result = subprocess.run(
        ["/bin/bash", str(SCRIPT), "on", "--yes"],
        capture_output=True,
        text=True,
        env=env,
    )
    assert result.returncode != 0
    assert env_file.read_text() == env_content  # unchanged


def test_on_tailscale_not_running(tmp_path: Path) -> None:
    """Tailscale 未运行 → 非 0 退出，env 文件不变。"""
    env_content = "ANTHROPIC_API_KEY=sk-secret\n"
    result, _ts, _inst, _curl, home_dir = run_script(
        tmp_path,
        "on",
        "--yes",
        env_content=env_content,
        fake_ts_status=NOT_RUNNING_STATUS_JSON,
    )
    assert result.returncode != 0
    assert home_dir.joinpath("env").read_text() == env_content


def test_on_no_cert(tmp_path: Path) -> None:
    """域名不在 CertDomains → 非 0 退出，提示启用证书，env 不变。"""
    env_content = "ANTHROPIC_API_KEY=sk-secret\n"
    result, _ts, _inst, _curl, home_dir = run_script(
        tmp_path,
        "on",
        "--yes",
        env_content=env_content,
        fake_ts_status=NO_CERT_STATUS_JSON,
    )
    assert result.returncode != 0
    assert home_dir.joinpath("env").read_text() == env_content
    assert "证书" in result.stderr or "CertDomains" in result.stderr


def test_on_443_taken(tmp_path: Path) -> None:
    """443 已被其他服务占用 → 非 0 退出，env 和 serve 均不变。"""
    env_content = "ANTHROPIC_API_KEY=sk-secret\n"
    result, ts_log, _inst, _curl, home_dir = run_script(
        tmp_path,
        "on",
        "--yes",
        env_content=env_content,
        fake_ts_serve_status=SERVE_TAKEN_JSON,
    )
    assert result.returncode != 0
    assert home_dir.joinpath("env").read_text() == env_content
    # serve --bg 不应被调用
    ts_args = ts_log.read_text() if ts_log.exists() else ""
    assert "serve --bg" not in ts_args


def test_on_bad_domain(tmp_path: Path) -> None:
    """域名含非法字符（注入字符） → 非 0 退出，env 不变。"""
    bad_status = json.dumps(
        {
            **_RUNNING_STATUS,
            "Self": {**_RUNNING_STATUS["Self"], "DNSName": "my$(cmd)host.ts.net."},
            "CertDomains": ["my$(cmd)host.ts.net"],
        }
    )
    env_content = "ANTHROPIC_API_KEY=sk-secret\n"
    result, _ts, _inst, _curl, home_dir = run_script(
        tmp_path,
        "on",
        "--yes",
        env_content=env_content,
        fake_ts_status=bad_status,
    )
    assert result.returncode != 0
    assert home_dir.joinpath("env").read_text() == env_content


def test_on_bad_login(tmp_path: Path) -> None:
    """账号含非法字符（引号/空格） → 非 0 退出，env 不变。"""
    bad_status = json.dumps(
        {
            **_RUNNING_STATUS,
            "User": {"123": {"LoginName": "me evil@example.com"}},
        }
    )
    env_content = "ANTHROPIC_API_KEY=sk-secret\n"
    result, _ts, _inst, _curl, home_dir = run_script(
        tmp_path,
        "on",
        "--yes",
        env_content=env_content,
        fake_ts_status=bad_status,
    )
    assert result.returncode != 0
    assert home_dir.joinpath("env").read_text() == env_content


def test_on_bad_login_backtick(tmp_path: Path) -> None:
    """账号含反引号 → 非 0 退出。"""
    bad_status = json.dumps(
        {
            **_RUNNING_STATUS,
            "User": {"123": {"LoginName": "me`cmd`@example.com"}},
        }
    )
    result, _ts, _inst, _curl, _hd = run_script(tmp_path, "on", "--yes", fake_ts_status=bad_status)
    assert result.returncode != 0


def test_on_idempotent(tmp_path: Path) -> None:
    """on 执行两次，env 文件最终内容相同。"""
    result1, _ts, _inst, _curl, home_dir = run_script(tmp_path, "on", "--yes")
    assert result1.returncode == 0, result1.stderr

    # Second run uses same home_dir; simulate by overriding
    second_result, _ts2, _inst2, _curl2, _ = run_script(
        tmp_path / "run2",
        "on",
        "--yes",
        env_content=(home_dir / "env").read_text(),
        fake_ts_serve_status=SERVE_OURS_JSON,  # 443 already ours
    )
    assert second_result.returncode == 0, second_result.stderr

    content1 = (home_dir / "env").read_text()
    content2 = (tmp_path / "run2" / "home" / "env").read_text()
    assert content1 == content2


def test_on_existing_users_preserved(tmp_path: Path) -> None:
    """on 保留已有的允许账号，并合并当前账号（不重复添加）。"""
    env_with_user = _ENV_TEMPLATE + "VIDLENS_REMOTE_USERS='other@example.com'\n"
    result, _ts, _inst, _curl, home_dir = run_script(
        tmp_path, "on", "--yes", env_content=env_with_user
    )
    assert result.returncode == 0, result.stderr

    content = (home_dir / "env").read_text()
    # Both users should be present
    assert "other@example.com" in content
    assert "me@example.com" in content
    # Comma-separated
    users_line = next(
        line
        for line in content.splitlines()
        if "VIDLENS_REMOTE_USERS=" in line and not line.startswith("#")
    )
    assert "," in users_line


def test_on_existing_users_no_duplicate(tmp_path: Path) -> None:
    """on 对同一账号不重复写入（大小写无关）。"""
    env_with_user = _ENV_TEMPLATE + "VIDLENS_REMOTE_USERS='ME@EXAMPLE.COM'\n"
    result, _ts, _inst, _curl, home_dir = run_script(
        tmp_path, "on", "--yes", env_content=env_with_user
    )
    assert result.returncode == 0, result.stderr

    content = (home_dir / "env").read_text()
    users_line = next(
        line
        for line in content.splitlines()
        if "VIDLENS_REMOTE_USERS=" in line and not line.startswith("#")
    )
    # Should appear only once
    assert users_line.count("@example.com") == 1


def test_on_no_funnel_calls(tmp_path: Path) -> None:
    """on 不调用 tailscale funnel 开启，不调用 serve reset。"""
    result, ts_log, _inst, _curl, _hd = run_script(tmp_path, "on", "--yes")
    assert result.returncode == 0, result.stderr

    ts_args = ts_log.read_text() if ts_log.exists() else ""
    # No funnel enable
    assert "funnel enable" not in ts_args
    assert "funnel on" not in ts_args
    # No serve reset
    assert "serve reset" not in ts_args


def test_on_443_already_ours_still_runs(tmp_path: Path) -> None:
    """443 已指向本服务时，on 仍成功（幂等 serve 调用）。"""
    result, ts_log, _inst, _curl, _hd = run_script(
        tmp_path, "on", "--yes", fake_ts_serve_status=SERVE_OURS_JSON
    )
    assert result.returncode == 0, result.stderr

    ts_args = ts_log.read_text()
    assert "serve --bg --https=443 http://127.0.0.1:8775" in ts_args


def test_on_bootstrap_regeneration_triggered(tmp_path: Path) -> None:
    """bootstrap 不含 caffeinate 时，on 调用 install-service.sh install。"""
    result, _ts, inst_log, _curl, _hd = run_script(
        tmp_path,
        "on",
        "--yes",
        bootstrap_content="# bootstrap without caffeinate\nexec uv run --frozen vidlens\n",
    )
    assert result.returncode == 0, result.stderr

    install_calls = inst_log.read_text() if inst_log.exists() else ""
    assert "install" in install_calls


def test_on_bootstrap_already_has_caffeinate_no_reinstall(tmp_path: Path) -> None:
    """bootstrap 已含 caffeinate 时，on 不重复调用 install。"""
    caffeinate_bootstrap = "# bootstrap\ncaffeinate -s -w $$\nexec uv run --frozen vidlens\n"
    result, _ts, inst_log, _curl, _hd = run_script(
        tmp_path, "on", "--yes", bootstrap_content=caffeinate_bootstrap
    )
    assert result.returncode == 0, result.stderr

    install_calls = inst_log.read_text() if inst_log.exists() else ""
    assert "install" not in install_calls


def test_on_yes_flag_skips_prompt(tmp_path: Path) -> None:
    """--yes 时不询问，即使有运行中的任务也继续。"""
    result, _ts, inst_log, _curl, _hd = run_script(
        tmp_path,
        "on",
        "--yes",
        fake_curl_jobs=JOBS_RUNNING_JSON,
    )
    assert result.returncode == 0, result.stderr
    # 重启被调用
    install_calls = inst_log.read_text() if inst_log.exists() else ""
    assert "restart" in install_calls


def test_on_running_jobs_prompt_cancel(tmp_path: Path) -> None:
    """有运行中的任务时，回答 N → 取消（不重启）。"""
    result, _ts, inst_log, _curl, _hd = run_script(
        tmp_path,
        "on",
        fake_curl_jobs=JOBS_RUNNING_JSON,
        stdin="n\n",
        bootstrap_content="# bootstrap without caffeinate\n",
    )
    # 取消退出 0
    assert result.returncode == 0
    install_calls = inst_log.read_text() if inst_log.exists() else ""
    assert "restart" not in install_calls
    assert "install" not in install_calls  # 确认前不重新生成 bootstrap（install 会重启服务）
    # 确认前不做任何改动
    assert (_hd / "env").read_text() == _ENV_TEMPLATE
    assert "serve --bg" not in (_ts.read_text() if _ts.exists() else "")


def test_on_no_env_file_exits(tmp_path: Path) -> None:
    """配置文件不存在（服务未安装）时，on 非 0 退出。"""
    result, _ts, _inst, _curl, _hd = run_script(tmp_path, "on", "--yes", env_content=None)
    assert result.returncode != 0
    assert "install" in result.stderr.lower() or "install" in result.stderr


def test_on_tagged_device_rejected(tmp_path: Path) -> None:
    """已打 tag 的设备（无法自动获取账号）→ 非 0 退出，提示用 --user。"""
    result, _ts, _inst, _curl, _hd = run_script(
        tmp_path, "on", "--yes", fake_ts_status=TAGGED_STATUS_JSON
    )
    assert result.returncode != 0
    assert "--user" in result.stderr


def test_on_user_flag_overrides_login(tmp_path: Path) -> None:
    """--user 参数覆盖自动获取的账号（包括 tagged 设备）。"""
    result, _ts, _inst, _curl, home_dir = run_script(
        tmp_path,
        "on",
        "--yes",
        "--user",
        "admin@example.com",
        fake_ts_status=TAGGED_STATUS_JSON,
    )
    assert result.returncode == 0, result.stderr
    content = (home_dir / "env").read_text()
    assert "admin@example.com" in content


# =========================================================
# 关闭（off）测试
# =========================================================


def test_off_basic(tmp_path: Path) -> None:
    """off 删除三项配置，调用 serve --https=443 off，调用 restart。"""
    env_with_remote = (
        _ENV_TEMPLATE
        + "VIDLENS_REMOTE_PORT='8775'\n"
        + "VIDLENS_REMOTE_HOST='myhost.example.ts.net'\n"
        + "VIDLENS_REMOTE_USERS='me@example.com'\n"
    )
    result, ts_log, inst_log, _curl, home_dir = run_script(
        tmp_path,
        "off",
        "--yes",
        env_content=env_with_remote,
        fake_ts_serve_status=SERVE_OURS_JSON,
    )
    assert result.returncode == 0, result.stderr

    content = (home_dir / "env").read_text()
    assert "VIDLENS_REMOTE_PORT" not in content
    assert "VIDLENS_REMOTE_HOST" not in content
    assert "VIDLENS_REMOTE_USERS" not in content

    ts_args = ts_log.read_text()
    assert "serve --https=443 off" in ts_args

    install_calls = inst_log.read_text()
    assert "restart" in install_calls


def test_off_other_lines_preserved(tmp_path: Path) -> None:
    """off 保留 env 文件的其他内容。"""
    env_with_remote = (
        "# comment\nANTHROPIC_API_KEY=sk-secret\n"
        "VIDLENS_REMOTE_PORT='8775'\n"
        "VIDLENS_REMOTE_HOST='myhost.example.ts.net'\n"
        "VIDLENS_REMOTE_USERS='me@example.com'\n"
    )
    result, _ts, _inst, _curl, home_dir = run_script(
        tmp_path,
        "off",
        "--yes",
        env_content=env_with_remote,
        fake_ts_serve_status=SERVE_OURS_JSON,
    )
    assert result.returncode == 0, result.stderr

    content = (home_dir / "env").read_text()
    assert "ANTHROPIC_API_KEY=sk-secret" in content
    assert "# comment" in content


def test_off_443_not_ours_no_serve_off(tmp_path: Path) -> None:
    """off：443 不指向本服务时，不调用 tailscale serve --https=443 off。"""
    env_with_remote = (
        _ENV_TEMPLATE
        + "VIDLENS_REMOTE_PORT='8775'\n"
        + "VIDLENS_REMOTE_HOST='myhost.example.ts.net'\n"
        + "VIDLENS_REMOTE_USERS='me@example.com'\n"
    )
    result, ts_log, _inst, _curl, home_dir = run_script(
        tmp_path,
        "off",
        "--yes",
        env_content=env_with_remote,
        fake_ts_serve_status=SERVE_TAKEN_JSON,
    )
    assert result.returncode == 0, result.stderr

    ts_args = ts_log.read_text() if ts_log.exists() else ""
    assert "serve --https=443 off" not in ts_args

    # 三项仍被删除
    content = (home_dir / "env").read_text()
    assert "VIDLENS_REMOTE_PORT" not in content


def test_off_no_funnel_calls(tmp_path: Path) -> None:
    """off 不调用 tailscale funnel 开启，不调用 serve reset。"""
    env_with_remote = (
        _ENV_TEMPLATE
        + "VIDLENS_REMOTE_PORT='8775'\n"
        + "VIDLENS_REMOTE_HOST='myhost.example.ts.net'\n"
        + "VIDLENS_REMOTE_USERS='me@example.com'\n"
    )
    result, ts_log, _inst, _curl, _hd = run_script(
        tmp_path,
        "off",
        "--yes",
        env_content=env_with_remote,
        fake_ts_serve_status=SERVE_OURS_JSON,
    )
    assert result.returncode == 0, result.stderr

    ts_args = ts_log.read_text() if ts_log.exists() else ""
    assert "funnel enable" not in ts_args
    assert "serve reset" not in ts_args


def test_off_env_mode_600(tmp_path: Path) -> None:
    """off 写入后 env 文件权限仍为 600。"""
    env_with_remote = (
        _ENV_TEMPLATE
        + "VIDLENS_REMOTE_PORT='8775'\n"
        + "VIDLENS_REMOTE_HOST='myhost.example.ts.net'\n"
        + "VIDLENS_REMOTE_USERS='me@example.com'\n"
    )
    result, _ts, _inst, _curl, home_dir = run_script(
        tmp_path,
        "off",
        "--yes",
        env_content=env_with_remote,
        fake_ts_serve_status=SERVE_OURS_JSON,
    )
    assert result.returncode == 0, result.stderr

    mode = stat.S_IMODE((home_dir / "env").stat().st_mode)
    assert mode == 0o600


# =========================================================
# 状态（status）测试
# =========================================================


def test_status_shows_config(tmp_path: Path) -> None:
    """status 显示已配置的三项值。"""
    env_with_remote = (
        _ENV_TEMPLATE
        + "VIDLENS_REMOTE_PORT='8775'\n"
        + "VIDLENS_REMOTE_HOST='myhost.example.ts.net'\n"
        + "VIDLENS_REMOTE_USERS='me@example.com'\n"
    )
    result, _ts, _inst, _curl, _hd = run_script(tmp_path, "status", env_content=env_with_remote)
    assert result.returncode == 0, result.stderr
    assert "8775" in result.stdout
    assert "myhost.example.ts.net" in result.stdout
    assert "me@example.com" in result.stdout


def test_status_shows_funnel(tmp_path: Path) -> None:
    """status 显示 Funnel 状态（通常为未开启）。"""
    result, ts_log, _inst, _curl, _hd = run_script(tmp_path, "status")
    assert result.returncode == 0, result.stderr
    ts_args = ts_log.read_text() if ts_log.exists() else ""
    assert "funnel status" in ts_args


def test_status_no_funnel_enable_or_reset(tmp_path: Path) -> None:
    """status 不开启 Funnel，不 reset serve。"""
    result, ts_log, _inst, _curl, _hd = run_script(tmp_path, "status")
    assert result.returncode == 0, result.stderr

    ts_args = ts_log.read_text() if ts_log.exists() else ""
    assert "funnel enable" not in ts_args
    assert "serve reset" not in ts_args


# =========================================================
# 生成的 bootstrap 包含条件式 caffeinate
# =========================================================


def test_install_sh_bootstrap_has_conditional_caffeinate() -> None:
    """
    install-service.sh 中生成 bootstrap 的 heredoc 含条件式 caffeinate。
    这是静态检查，不运行 install-service.sh。
    """
    content = INSTALL_SH.read_text()
    # 防睡眠条件块必须在 heredoc 中
    assert "caffeinate -s -w" in content, "bootstrap heredoc 应含 caffeinate -s -w"
    # 必须是有条件的（检查 VIDLENS_REMOTE_USERS）
    assert "VIDLENS_REMOTE_USERS" in content
    # 条件块在 exec uv run 之前（字符偏移检查）
    caffeinate_pos = content.index("caffeinate -s -w")
    exec_pos = content.index("exec uv run --frozen vidlens")
    assert caffeinate_pos < exec_pos, "caffeinate 应出现在 exec uv run 之前"


def test_install_sh_uninstall_hints_remote_off() -> None:
    """install-service.sh 的 uninstall() 包含提示先执行 remote-access.sh off。"""
    content = INSTALL_SH.read_text()
    # 找到 uninstall 函数
    assert "remote-access.sh off" in content, "uninstall() 应提示先执行 remote-access.sh off"


# =========================================================
# 审读后补充：Serve 状态读取失败、443 上还有其他配置、配置值不合法、端口来源
# =========================================================

SERVE_OURS_PLUS_OTHER_JSON = json.dumps(
    {
        "TCP": {"443": {"HTTPS": True}},
        "Web": {
            "myhost.example.ts.net:443": {
                "Handlers": {
                    "/": {"Proxy": "http://127.0.0.1:8775"},
                    "/grafana": {"Proxy": "http://127.0.0.1:3000"},
                }
            }
        },
    }
)


def test_on_serve_status_error_changes_nothing(tmp_path: Path) -> None:
    """读不到 Serve 状态时不能当作 443 空闲。"""
    result, ts_log, inst_log, _curl, home_dir = run_script(
        tmp_path, "on", "--yes", extra_env={"FAKE_TS_SERVE_FAIL": "1"}
    )
    assert result.returncode != 0
    assert (home_dir / "env").read_text() == _ENV_TEMPLATE
    assert "serve --bg" not in ts_log.read_text()
    assert not inst_log.exists()


def test_off_serve_status_error_changes_nothing(tmp_path: Path) -> None:
    env = _ENV_TEMPLATE + "VIDLENS_REMOTE_PORT='8775'\nVIDLENS_REMOTE_USERS='me@example.com'\n"
    result, ts_log, inst_log, _curl, home_dir = run_script(
        tmp_path, "off", "--yes", env_content=env, extra_env={"FAKE_TS_SERVE_FAIL": "1"}
    )
    assert result.returncode != 0
    assert (home_dir / "env").read_text() == env
    assert "off" not in ts_log.read_text().replace("serve status --json", "")
    assert not inst_log.exists()


def test_on_443_with_other_handlers_is_taken(tmp_path: Path) -> None:
    """443 上除了本服务还有其他路径：不覆盖。"""
    result, ts_log, _inst, _curl, home_dir = run_script(
        tmp_path, "on", "--yes", fake_ts_serve_status=SERVE_OURS_PLUS_OTHER_JSON
    )
    assert result.returncode != 0
    assert (home_dir / "env").read_text() == _ENV_TEMPLATE
    assert "serve --bg" not in ts_log.read_text()


def test_off_443_with_other_handlers_not_removed(tmp_path: Path) -> None:
    """443 上还有其他路径：off 不撤销整个 443。"""
    env = _ENV_TEMPLATE + "VIDLENS_REMOTE_PORT='8775'\n"
    result, ts_log, _inst, _curl, _home = run_script(
        tmp_path, "off", "--yes", env_content=env, fake_ts_serve_status=SERVE_OURS_PLUS_OTHER_JSON
    )
    assert result.returncode == 0, result.stderr
    assert "serve --https=443 off" not in ts_log.read_text()


@pytest.mark.parametrize(
    "line",
    [
        "VIDLENS_REMOTE_PORT='8775; touch /tmp/pwned'\n",
        "VIDLENS_REMOTE_PORT=99999\n",
        "VIDLENS_REMOTE_USERS='me@example.com,bad user'\n",
        'VIDLENS_REMOTE_USERS="x\'y@example.com"\n',
    ],
)
def test_on_rejects_bad_existing_values(tmp_path: Path, line: str) -> None:
    """配置文件里已有的值也要校验，不合法时不写入。"""
    env = _ENV_TEMPLATE + line
    result, ts_log, _inst, _curl, home_dir = run_script(tmp_path, "on", "--yes", env_content=env)
    assert result.returncode != 0
    assert (home_dir / "env").read_text() == env
    assert "serve --bg" not in ts_log.read_text()


def test_health_port_read_from_env_file(tmp_path: Path) -> None:
    """轮询健康检查用配置文件中的 VIDLENS_PORT（与 bootstrap 一致）。"""
    env = _ENV_TEMPLATE.replace("VIDLENS_PORT=8765", "VIDLENS_PORT=9123")
    result, _ts, _inst, curl_log, _home = run_script(
        tmp_path, "on", "--yes", env_content=env, extra_env={"VIDLENS_CURL_BASE": ""}
    )
    assert result.returncode == 0, result.stderr
    assert "http://127.0.0.1:9123/api/health" in curl_log.read_text()


@pytest.mark.parametrize(
    "env_line",
    ["VIDLENS_PORT=8775\n", "VIDLENS_REMOTE_PORT='8765'\n"],
)
def test_on_rejects_remote_port_equal_local(tmp_path: Path, env_line: str) -> None:
    """远程端口与本机端口相同时拒绝：否则 Serve 会把 tailnet 流量转到免身份的本机端口。"""
    env = _ENV_TEMPLATE.replace("VIDLENS_PORT=8765\n", "") + env_line
    result, ts_log, _inst, _curl, home_dir = run_script(tmp_path, "on", "--yes", env_content=env)
    assert result.returncode != 0
    assert (home_dir / "env").read_text() == env
    assert "serve --bg" not in ts_log.read_text()


def test_on_foreground_serve_on_443_is_taken(tmp_path: Path) -> None:
    """前台 tailscale serve 占用 443 时视为被占用，什么都不改。"""
    serve = json.dumps({"Foreground": {"session1": {"TCP": {"443": {"HTTPS": True}}, "Web": {}}}})
    result, ts_log, inst_log, _curl, home_dir = run_script(
        tmp_path, "on", "--yes", fake_ts_serve_status=serve
    )
    assert result.returncode != 0
    assert (home_dir / "env").read_text() == _ENV_TEMPLATE
    assert "serve --bg" not in ts_log.read_text()
    assert not inst_log.exists()


def test_on_serve_failure_leaves_env_unchanged(tmp_path: Path) -> None:
    """tailscale serve 本身失败时，配置文件不变、不重启。"""
    result, _ts, inst_log, _curl, home_dir = run_script(
        tmp_path,
        "on",
        "--yes",
        bootstrap_content="# bootstrap without caffeinate\n",
        extra_env={"FAKE_TS_SERVE_EXIT": "1"},
    )
    assert result.returncode != 0
    assert (home_dir / "env").read_text() == _ENV_TEMPLATE
    assert not inst_log.exists()


@pytest.mark.parametrize("dns", ["my host.example.ts.net.", "myhost.example.ts.net\n."])
def test_on_rejects_domain_with_whitespace(tmp_path: Path, dns: str) -> None:
    status = json.dumps(
        {
            **_RUNNING_STATUS,
            "Self": {**_RUNNING_STATUS["Self"], "DNSName": dns},
            "CertDomains": [dns.rstrip(".").lower()],
        }
    )
    result, ts_log, _inst, _curl, home_dir = run_script(
        tmp_path, "on", "--yes", fake_ts_status=status
    )
    assert result.returncode != 0
    assert (home_dir / "env").read_text() == _ENV_TEMPLATE
    assert "serve --bg" not in ts_log.read_text()
