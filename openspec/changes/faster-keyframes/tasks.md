## 1. 实现

- [x] 1.1 [media] 场景检测顺带输出缩略图；用缩略图去重和挑选，只截最终入选的画面。
  - 文件：`src/vidlens/media/ffmpeg.py`、`src/vidlens/media/keyframes.py`、`tests/media/test_keyframes.py`。
  - 验收：覆盖 keyframe-extraction 新增的各场景；现有测试的断言不削弱；取消与超时行为不变；上万个切换点时去重不成为新瓶颈。
  - 依赖：无。

## 2. 验证

- [x] 2.1 [infra] 本机门禁：ruff、format、mypy、pytest、`openspec validate --strict`。依赖：1.1。
- [x] 2.2 [qa] 新旧实现对比：同一批视频的截图结果与耗时。依赖：1.1。
- [ ] 2.3 [infra] 独立审查与 CI；写 `verification.md`。依赖：2.1、2.2。
