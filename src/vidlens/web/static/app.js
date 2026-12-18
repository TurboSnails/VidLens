/**
 * VidLens 前端主逻辑
 * 原生 ES 模块，无外部依赖，无 CDN。
 */

// ── 错误码友好提示 ────────────────────────────────────────────────────
const ERROR_MESSAGES = {
  INVALID_INPUT: "输入格式无效，请粘贴有效的视频链接",
  UNSUPPORTED_URL: "不支持该链接，目前仅支持 YouTube 和 X（Twitter）视频",
  PLATFORM_NOT_SUPPORTED_YET: "该平台暂不支持，敬请期待",
  NOT_FOUND: "任务不存在",
  INVALID_STATE: "当前状态不允许此操作",
};

function friendlyError(code, message) {
  // issue 2: 后端消息优先，仅在无消息时回退到本地表格
  return message || ERROR_MESSAGES[code] || "未知错误";
}

// ── 阶段中文名 ────────────────────────────────────────────────────────
const STAGE_NAMES = {
  resolving: "解析链接",
  downloading: "下载视频",
  transcribing: "转写与截帧",
  extracting_frames: "提取关键帧",
  analyzing: "AI 分析",
  rendering: "生成文档",
};

// ── 状态中文名 ────────────────────────────────────────────────────────
const STATUS_NAMES = {
  queued: "排队中",
  running: "处理中",
  done: "已完成",
  failed: "失败",
  cancelled: "已取消",
};

// ── 平台中文名 ────────────────────────────────────────────────────────
const PLATFORM_NAMES = {
  youtube: "YouTube",
  x: "X（Twitter）",
  douyin: "抖音",
  bilibili: "B 站",
  weixin_channels: "微信视频号",
  xiaohongshu: "小红书",
};

// ── API 请求工具 ──────────────────────────────────────────────────────
// issue 6: 捕获网络异常和非 JSON 响应，始终返回结构化结果
async function apiFetch(path, options = {}) {
  try {
    const resp = await fetch(path, {
      headers: { "Content-Type": "application/json" },
      ...options,
    });
    let data;
    try {
      data = await resp.json();
    } catch {
      data = { error: { code: "INTERNAL", message: "服务器响应异常" } };
    }
    return { ok: resp.ok, status: resp.status, data };
  } catch {
    return { ok: false, status: 0, data: { error: { code: "INTERNAL", message: "网络连接失败" } } };
  }
}

// ── 健康检查 ──────────────────────────────────────────────────────────
async function checkHealth() {
  const banner = document.getElementById("health-banner");
  try {
    const { ok, data } = await apiFetch("/api/health");
    if (!ok) return;

    const warnings = [];
    if (!data.ffmpeg) {
      warnings.push("未检测到 ffmpeg / ffprobe，请先安装（brew install ffmpeg）");
    }
    if (!data.llm_configured) {
      warnings.push(
        "未配置模型凭据，请设置环境变量 ANTHROPIC_API_KEY 或运行 ant auth login"
      );
    }

    if (warnings.length > 0) {
      banner.classList.remove("hidden");
      banner.textContent = "⚠️ 环境问题：" + warnings.join("；");
    } else {
      banner.classList.add("hidden");
    }
  } catch {
    // 忽略健康检查失败
  }
}

// ── 任务列表 ──────────────────────────────────────────────────────────
let currentDetailId = null;
// issue 10: 每个任务 ID 独立的轮询计时器
const pollTimers = {};

async function loadJobList() {
  const { ok, data } = await apiFetch("/api/jobs");
  if (!ok) return;

  const container = document.getElementById("jobs-list");
  const jobs = data.jobs || [];

  if (jobs.length === 0) {
    container.innerHTML = "";
    const hint = document.createElement("p");
    hint.className = "empty-hint";
    hint.textContent = "暂无任务";
    container.appendChild(hint);
    return;
  }

  container.innerHTML = "";
  for (const job of jobs) {
    const card = buildJobCard(job);
    container.appendChild(card);
  }
}

function buildJobCard(job) {
  const card = document.createElement("div");
  card.className = `job-card status-${job.status}`;
  card.dataset.jobId = job.id;

  const title = document.createElement("div");
  title.className = "job-title";
  const titleText = job.meta?.title || job.url || job.input;
  title.textContent = titleText;

  const meta = document.createElement("div");
  meta.className = "job-meta";
  const platform = PLATFORM_NAMES[job.platform] || job.platform;
  const status = STATUS_NAMES[job.status] || job.status;
  const created = new Date(job.created_at).toLocaleString("zh-CN");
  meta.textContent = `${platform} · ${status}`;
  if (job.video_type) {
    meta.textContent += ` · ${job.video_type === "project" ? "项目型" : "内容型"}`;
  }

  const time = document.createElement("div");
  time.className = "job-time";
  time.textContent = created;

  card.appendChild(title);
  card.appendChild(meta);
  card.appendChild(time);

  if (job.status === "running" || job.status === "queued") {
    const bar = buildProgressBar(job.progress);
    card.appendChild(bar);
  }

  card.addEventListener("click", () => openDetail(job.id));
  return card;
}

function buildProgressBar(progress) {
  const wrap = document.createElement("div");
  wrap.className = "progress-wrap";
  const bar = document.createElement("div");
  bar.className = "progress-bar";
  bar.style.width = `${progress}%`;
  wrap.appendChild(bar);
  return wrap;
}

// ── 任务详情 ──────────────────────────────────────────────────────────
async function openDetail(jobId) {
  currentDetailId = jobId;
  document.getElementById("job-detail").classList.remove("hidden");
  await refreshDetail(jobId);
  schedulePoll(jobId);
}

function closeDetail() {
  document.getElementById("job-detail").classList.add("hidden");
  currentDetailId = null;
  // issue 10: 清理所有轮询计时器
  for (const id of Object.keys(pollTimers)) {
    clearTimeout(pollTimers[id]);
    delete pollTimers[id];
  }
}

// issue 6: 轮询出错时继续，显示连接中断提示
// issue 10: 每个 jobId 独立计时器，await 后检查 currentDetailId
function schedulePoll(jobId) {
  if (pollTimers[jobId]) clearTimeout(pollTimers[jobId]);
  pollTimers[jobId] = setTimeout(async () => {
    if (currentDetailId !== jobId) return;
    let job = null;
    try {
      const { ok, data } = await apiFetch(`/api/jobs/${jobId}`);
      if (currentDetailId !== jobId) return; // issue 10: 切换后丢弃
      if (!ok) {
        // issue 6: 显示重试提示，继续轮询
        const statusEl = document.querySelector(".detail-status");
        if (statusEl) statusEl.textContent = "连接中断，正在重试…";
        schedulePoll(jobId);
        return;
      }
      job = data;
    } catch {
      if (currentDetailId !== jobId) return;
      schedulePoll(jobId);
      return;
    }

    await refreshDetail(jobId);
    if (currentDetailId !== jobId) return; // issue 10: 再次检查
    await loadJobList();

    if (job.status !== "done" && job.status !== "failed" && job.status !== "cancelled") {
      schedulePoll(jobId);
    } else {
      delete pollTimers[jobId];
    }
  }, 1500);
}

async function refreshDetail(jobId) {
  const { ok, data: job } = await apiFetch(`/api/jobs/${jobId}`);
  if (!ok) return;

  const container = document.getElementById("detail-content");
  container.innerHTML = "";

  // 基本信息
  const info = document.createElement("div");
  info.className = "detail-info";

  const urlEl = document.createElement("p");
  urlEl.className = "detail-url";
  urlEl.textContent = job.meta?.title || job.url || job.input;
  info.appendChild(urlEl);

  const statusEl = document.createElement("p");
  statusEl.className = `detail-status status-${job.status}`;
  const stageName = job.stage ? (STAGE_NAMES[job.stage] || job.stage) : "";
  const statusText = STATUS_NAMES[job.status] || job.status;
  statusEl.textContent = stageName ? `${statusText} · ${stageName}` : statusText;
  info.appendChild(statusEl);

  if (job.stage_message) {
    const msgEl = document.createElement("p");
    msgEl.className = "detail-stage-message";
    msgEl.textContent = job.stage_message;
    info.appendChild(msgEl);
  }

  container.appendChild(info);

  // 进度条
  if (job.status === "running" || job.status === "queued") {
    const progressSection = document.createElement("div");
    progressSection.className = "detail-progress";
    const pct = document.createElement("span");
    pct.textContent = `${job.progress}%`;
    progressSection.appendChild(pct);
    const bar = buildProgressBar(job.progress);
    progressSection.appendChild(bar);
    container.appendChild(progressSection);
  }

  // 错误信息
  if (job.error) {
    const errEl = document.createElement("div");
    errEl.className = "detail-error";
    const errMsg = document.createElement("p");
    errMsg.textContent = `错误（${job.error.code}）：${job.error.message}`;
    errEl.appendChild(errMsg);
    container.appendChild(errEl);
  }

  // 操作按钮
  const actions = document.createElement("div");
  actions.className = "detail-actions";

  if (job.status === "queued" || job.status === "running") {
    const cancelBtn = document.createElement("button");
    cancelBtn.className = "btn btn-danger";
    cancelBtn.textContent = "取消";
    cancelBtn.addEventListener("click", async () => {
      await apiFetch(`/api/jobs/${jobId}/cancel`, { method: "POST" });
      await refreshDetail(jobId);
      await loadJobList();
    });
    actions.appendChild(cancelBtn);
  }

  if (job.status === "failed" || job.status === "cancelled") {
    const retryBtn = document.createElement("button");
    retryBtn.className = "btn btn-primary";
    retryBtn.textContent = "重试";
    retryBtn.addEventListener("click", async () => {
      await apiFetch(`/api/jobs/${jobId}/retry`, { method: "POST" });
      await refreshDetail(jobId);
      await loadJobList();
      schedulePoll(jobId);
    });
    actions.appendChild(retryBtn);
  }

  container.appendChild(actions);

  // 文档预览（done）
  if (job.status === "done") {
    const { ok: reportOk, data: reportData } = await apiFetch(`/api/jobs/${jobId}/report`);
    if (reportOk) {
      const previewSection = document.createElement("div");
      previewSection.className = "report-preview";

      const downloadLink = document.createElement("a");
      downloadLink.href = `/api/jobs/${jobId}/report.zip`;
      downloadLink.className = "btn btn-secondary";
      downloadLink.textContent = "下载 Markdown（zip）";
      downloadLink.download = `vidlens-${jobId}.zip`;
      previewSection.appendChild(downloadLink);

      const previewEl = document.createElement("div");
      previewEl.className = "report-html";
      // 后端已禁用原始 HTML，使用 innerHTML 展示渲染后的内容
      previewEl.innerHTML = reportData.html;
      previewSection.appendChild(previewEl);

      container.appendChild(previewSection);
    }
  }
}

// ── 提交 ──────────────────────────────────────────────────────────────
async function submitJob() {
  const input = document.getElementById("url-input").value.trim();
  const errorEl = document.getElementById("submit-error");
  errorEl.classList.add("hidden");
  errorEl.textContent = "";

  if (!input) {
    errorEl.textContent = "请输入视频链接";
    errorEl.classList.remove("hidden");
    return;
  }

  const btn = document.getElementById("submit-btn");
  btn.disabled = true;
  btn.textContent = "提交中…";

  try {
    const { ok, data } = await apiFetch("/api/jobs", {
      method: "POST",
      body: JSON.stringify({ input }),
    });

    if (!ok) {
      const msg = friendlyError(data.error?.code, data.error?.message || "提交失败");
      errorEl.textContent = msg;
      errorEl.classList.remove("hidden");
      return;
    }

    document.getElementById("url-input").value = "";
    await loadJobList();
    openDetail(data.id);
  } finally {
    btn.disabled = false;
    btn.textContent = "开始分析";
  }
}

// ── 初始化 ────────────────────────────────────────────────────────────
document.getElementById("submit-btn").addEventListener("click", submitJob);

document.getElementById("url-input").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
    submitJob();
  }
});

document.getElementById("close-detail").addEventListener("click", closeDetail);

// 初始加载
checkHealth();
loadJobList();

// 每 10 秒刷新任务列表（后台任务变化）
setInterval(loadJobList, 10000);
