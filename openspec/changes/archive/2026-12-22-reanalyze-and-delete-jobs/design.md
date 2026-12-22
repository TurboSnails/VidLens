## 决策

**D1 重新分析 = 新建任务，不在原任务内存多份结果。** 任务状态机、取消、重试、下载、删除全部沿用；新分析失败不影响旧文档。代价是截图和转写多占一份空间（通常几 MB），换来两份任务可以各自独立删除。用复制，不用硬链接或引用。

**D2 `Job.source_job_id`** 指向**最初**的任务：对派生任务再分析时沿用它的 `source_job_id`，否则为原任务 ID。版本组 = `source_job_id or id` 相同的任务。最初的任务被删后该 ID 只作为组标识，不要求存在。老 `job.json` 没有该字段时为 `None`。

**D3 新任务落盘顺序。** 先把 `meta.json`、`transcript.json`、`frames.json` 与截图写进新目录，最后写 `job.json`；中途失败则删除新目录。没有 `job.json` 的目录不会被列出或恢复。上传任务同样先放好视频文件，再写 `job.json` 并入队；若进程恰好在两步之间被强制结束，会留下一个不可见的目录，不自动清理。

**D4 流水线跳过下载。** 顺序：先看 `media.json` 与视频是否可复用（保持不变，完成后的清理依赖它）；否则若 `transcript.json` 存在，且截图齐全（`frames.json` 中的文件都在）或为纯音频，则跳过下载；否则下载。
`media.json` 记录的路径失效（如数据目录换了位置）时，按文件名在该任务的 `upload/` 与任务目录内重新定位，不接受符号链接和任务目录以外的文件。任务完成且没有可用视频时，清掉残留的 `media.json`。

**D5 删除。** 在 `JobManager._lock` 内确认已结束且不是正在收尾的任务，把目录改名为 `jobs/.trash-<id>`，再在锁外递归删除。改名是原子的，之后任务即不可见；删除失败只记警告，启动时清理 `.trash-*`。`JobStore.list` 只认合法 ID 的目录名。
重试、重新分析的「读取状态并改动」也放进同一把锁，避免与删除交错后把任务写回来。

**D6 网页二次确认**用页面内的确认条，不用浏览器弹窗。

## 接口

| 接口 | 成功 | 错误 |
| --- | --- | --- |
| `POST /api/jobs/{id}/reanalyze`，请求体可省略，`{"provider": "claude"}` | 201 新任务 | 400 `INVALID_INPUT`；404 `NOT_FOUND`；409 `INVALID_STATE`；507 `INSUFFICIENT_STORAGE`；500 `INTERNAL` |
| `GET /api/jobs/{id}/versions` | 200 `{"jobs": [Job…]}`，含自己，按创建时间倒序 | 404 `NOT_FOUND` |
| `DELETE /api/jobs/{id}` | 204 无内容 | 404 `NOT_FOUND`；409 `INVALID_STATE`；507 `INSUFFICIENT_STORAGE`；500 `INTERNAL` |
| `GET /api/jobs?limit=50` | 200 `{"jobs": […], "total": 60}` | 400 `INVALID_INPUT`（非整数或小于 1） |

`Job` 新增 `source_job_id: string | null`。

**向后兼容**：已有接口只增加字段（`total`、`source_job_id`）；老任务文件可直接读取；回滚后旧代码忽略新字段，派生任务仍是普通的已完成任务。

**回滚注意**：回滚前先启动一次新版，让它清完 `.trash-*`，否则旧代码可能把没删完的任务重新列出。尚未完成的上传类派生任务在旧代码下会因缺少原视频而失败，已完成的不受影响。

## 审查结论

风险集中在删除：路径只由校验过的任务 ID 拼出；与运行、重试、重新分析互斥；写操作沿用现有的来源检查。不引入新错误码。
