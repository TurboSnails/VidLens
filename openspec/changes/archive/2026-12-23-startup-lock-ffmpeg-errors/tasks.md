## 1. 实现

- [x] 1.1 [后端] 数据目录独占锁。
  - 文件：`src/vidlens/instance_lock.py`（新）、`src/vidlens/__main__.py`、`tests/test_instance_lock.py`（新）、`README.md`。
  - 验收：覆盖 `local-service` 全部场景，含真实双进程与强制结束。
  - 依赖：无。
- [x] 1.2 [后端] ffmpeg 失败原因。
  - 文件：`src/vidlens/media/{ffmpeg,keyframes}.py`、`tests/media/test_ffmpeg_errors.py`（新）。
  - 验收：覆盖 `keyframe-extraction` 新增场景，使用真实 ffmpeg。
  - 依赖：无。

## 2. 验证

- [x] 2.1 [infra] 门禁：ruff、format、mypy、pytest、`openspec validate --strict`。依赖：1.1、1.2。
- [x] 2.2 [infra] 独立审查、CI；写 `verification.md`。依赖：2.1。
