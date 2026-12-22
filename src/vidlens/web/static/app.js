/**
 * VidLens 前端主逻辑
 * 原生 ES 模块，无外部依赖，无 CDN。
 */

// ── 错误码友好提示 ────────────────────────────────────────────────────
const ERROR_MESSAGES = {
  INVALID_INPUT: "输入格式无效，请粘贴有效的视频链接",
  UNSUPPORTED_URL: "不支持该链接，目前仅支持 YouTube、X（Twitter）、抖音和 B 站视频",
  PLATFORM_NOT_SUPPORTED_YET: "该平台暂不支持，敬请期待",
  NOT_FOUND: "任务不存在",
  INVALID_STATE: "当前状态不允许此操作",
  UNSUPPORTED_FILE: "不支持该文件格式，请上传视频或音频文件",
  FILE_TOO_LARGE: "文件超出大小限制",
  INSUFFICIENT_STORAGE: "服务器磁盘空间不足，请稍后再试",
  VIDEO_TOO_LONG: "视频时长超出限制",
  FORBIDDEN: "上传被拒绝（跨站请求校验失败）",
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
  local: "本地文件",
};

// ── 分析模型 ──────────────────────────────────────────────────────────
const LLM_STORAGE_KEY = "vidlens.llmProvider";
const llmState = {
  providers: [],          // [{id, name, configured, model}]，来自健康检查
  defaultProvider: null,  // 配置的默认模型
};

// 默认模型不可用时的配置办法
const LLM_SETUP_HINTS = {
  codex: "默认分析模型 Codex 不可用：请安装 Codex CLI，并在终端执行 codex login 登录",
  gemini:
    "默认分析模型 Gemini 未配置：请在 Google AI Studio 创建免费 key，写入服务配置文件的 GEMINI_API_KEY 后重启服务",
  claude: "未配置 Claude 凭据，请设置环境变量 ANTHROPIC_API_KEY 或运行 ant auth login",
};

function providerName(id) {
  const p = llmState.providers.find((x) => x.id === id);
  return p ? p.name : id;
}

// 用健康检查中的模型列表填充下拉框；未配置的标注「（未配置）」，仍可选择
function fillProviderSelect(select, selected) {
  select.replaceChildren();
  for (const p of llmState.providers) {
    const opt = document.createElement("option");
    opt.value = p.id;
    opt.textContent = p.configured ? p.name : `${p.name}（未配置）`;
    select.appendChild(opt);
  }
  if (llmState.providers.some((p) => p.id === selected)) {
    select.value = selected;
  }
}

function initProviderSelect() {
  const select = document.getElementById("llm-provider-select");
  if (!select) return;
  if (llmState.providers.length === 0) {
    select.parentElement.querySelector(".llm-label")?.classList.add("hidden");
    select.classList.add("hidden");
    return;
  }
  let saved = null;
  try {
    saved = localStorage.getItem(LLM_STORAGE_KEY);
  } catch {
    saved = null;
  }
  const known = llmState.providers.some((p) => p.id === saved);
  fillProviderSelect(select, known ? saved : llmState.defaultProvider);
}

// 当前选中的分析模型；没有下拉框选项时返回 null（由服务端用默认值）
function selectedProvider() {
  const select = document.getElementById("llm-provider-select");
  if (!select || llmState.providers.length === 0) return null;
  return select.value || null;
}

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

// ── 上传配置（从健康检查获取） ────────────────────────────────────────
let uploadConfig = {
  maxUploadMb: null,       // null = 不预检
  uploadExtensions: null,  // null = 不预检
};

// ── 健康检查 ──────────────────────────────────────────────────────────
async function checkHealth() {
  const banner = document.getElementById("health-banner");
  try {
    const { ok, data } = await apiFetch("/api/health");
    if (!ok) return;

    // 读取上传配置
    if (typeof data.max_upload_mb === "number") {
      uploadConfig.maxUploadMb = data.max_upload_mb;
    }
    if (Array.isArray(data.upload_extensions)) {
      uploadConfig.uploadExtensions = data.upload_extensions;
      updateUploadHint();
    }

    const warnings = [];
    if (!data.ffmpeg) {
      warnings.push("未检测到 ffmpeg / ffprobe，请先安装（brew install ffmpeg）");
    }
    if (Array.isArray(data.llm_providers)) {
      llmState.providers = data.llm_providers;
      llmState.defaultProvider = data.llm_provider || null;
      initProviderSelect();
    }
    if (!data.llm_configured) {
      warnings.push(
        LLM_SETUP_HINTS[data.llm_provider] || LLM_SETUP_HINTS.claude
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

function updateUploadHint() {
  const el = document.getElementById("upload-hint-formats");
  if (!el) return;
  const exts = uploadConfig.uploadExtensions;
  const mb = uploadConfig.maxUploadMb;
  let text = "";
  if (exts && exts.length > 0) {
    text = "支持 " + exts.join("、") + " 格式";
  } else {
    text = "支持 mp4、mov、mp3、m4a 等视频和音频格式";
  }
  if (mb) {
    text += "，最大 " + mb + " MB";
  }
  el.textContent = text;
}

// ── 任务列表 ──────────────────────────────────────────────────────────
let currentDetailId = null;
let shownDetailId = null; // #detail-content 里的内容属于哪个任务
// issue 10: 每个任务 ID 独立的轮询计时器
const pollTimers = {};
// 取消 / 重试的状态：详情会被自动刷新重建，所以存在模块级变量里
let actionError = null; // {jobId, message, provider?}
const pendingActions = new Set(); // 请求进行中的任务 ID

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
  // issue: local 任务 job.url 是 "local:<文件名>"，不应作为显示标题
  const titleText = job.meta?.title || job.input || (job.platform !== "local" ? job.url : null) || "";
  title.textContent = titleText;

  const meta = document.createElement("div");
  meta.className = "job-meta";
  let platform = PLATFORM_NAMES[job.platform] || job.platform;
  if (job.meta?.audio_only) platform += "（音频）";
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
  if (actionError?.jobId !== jobId) actionError = null;
  document.getElementById("job-detail").classList.remove("hidden");
  if (shownDetailId !== jobId) showDetailPlaceholder(jobId);
  const job = await refreshDetail(jobId);
  if (currentDetailId !== jobId) return; // 已切走，不为旧任务发起轮询
  // 已结束的任务不再轮询：避免重绘清掉用户在重试下拉框里的选择
  if (!job || !["done", "failed", "cancelled"].includes(job.status)) {
    schedulePoll(jobId);
  }
}

// 切换任务时立即换掉旧内容，避免在新任务加载完之前操作到旧任务
function showDetailPlaceholder(jobId) {
  const el = document.createElement("p");
  el.className = "detail-status"; // 轮询失败时会在这里显示连接中断
  el.textContent = "加载中…";
  document.getElementById("detail-content").replaceChildren(el);
  shownDetailId = jobId;
}

function closeDetail() {
  document.getElementById("job-detail").classList.add("hidden");
  currentDetailId = null;
  actionError = null;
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
  if (!ok || currentDetailId !== jobId) return null; // 已切换任务时不渲染

  const container = document.getElementById("detail-content");
  container.innerHTML = "";

  // 基本信息
  const info = document.createElement("div");
  info.className = "detail-info";

  const urlEl = document.createElement("p");
  urlEl.className = "detail-url";
  // local 任务 job.url 是 "local:<文件名>"，不作为标题或链接显示
  urlEl.textContent = job.meta?.title || job.input || (job.platform !== "local" ? job.url : null) || "";
  info.appendChild(urlEl);

  const statusEl = document.createElement("p");
  statusEl.className = `detail-status status-${job.status}`;
  const stageName = job.stage ? (STAGE_NAMES[job.stage] || job.stage) : "";
  const statusText = STATUS_NAMES[job.status] || job.status;
  statusEl.textContent = stageName ? `${statusText} · ${stageName}` : statusText;
  info.appendChild(statusEl);

  if (job.llm_provider) {
    const providerEl = document.createElement("p");
    providerEl.className = "detail-provider";
    providerEl.textContent = `分析模型：${providerName(job.llm_provider)}`;
    info.appendChild(providerEl);
  }

  if (job.stage_message && (job.status === "running" || job.status === "queued")) {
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
      await runJobAction(jobId, "cancel", { method: "POST" });
      await loadJobList();
    });
    actions.appendChild(cancelBtn);
  }

  if (job.status === "failed" || job.status === "cancelled") {
    // 可换一个分析模型重试（已完成的下载、转写、截图会复用）
    let retrySelect = null;
    if (llmState.providers.length > 0) {
      retrySelect = document.createElement("select");
      retrySelect.className = "llm-select";
      retrySelect.setAttribute("aria-label", "重试使用的分析模型");
      // 重试失败后保留用户所选的模型
      const chosen = actionError?.jobId === jobId ? actionError.provider : null;
      fillProviderSelect(retrySelect, chosen || job.llm_provider || llmState.defaultProvider);
      actions.appendChild(retrySelect);
    }
    const retryBtn = document.createElement("button");
    retryBtn.className = "btn btn-primary";
    retryBtn.textContent = "重试";
    retryBtn.addEventListener("click", async () => {
      const options = { method: "POST" };
      if (retrySelect && retrySelect.value) {
        options.body = JSON.stringify({ provider: retrySelect.value });
      }
      const { ok, latest } = await runJobAction(jobId, "retry", options, retrySelect?.value);
      await loadJobList();
      // 重试被拒但任务实际在运行（如已在另一台设备上重试）时，也要继续轮询
      if (ok || ["queued", "running"].includes(latest?.status)) schedulePoll(jobId);
    });
    actions.appendChild(retryBtn);
  }

  container.appendChild(actions);
  syncActionState(jobId);

  // 文档预览（done）
  if (job.status === "done") {
    const { ok: reportOk, data: reportData } = await apiFetch(`/api/jobs/${jobId}/report`);
    // 等待期间详情可能已重建或切换到别的任务
    if (reportOk && actions.isConnected && currentDetailId === jobId) {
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
  return job;
}

// 发送取消 / 重试请求并刷新详情，返回请求是否成功和最新任务；失败原因记入 actionError
async function runJobAction(jobId, action, options, provider) {
  actionError = null;
  pendingActions.add(jobId);
  syncActionState(jobId);
  const { ok, data } = await apiFetch(`/api/jobs/${jobId}/${action}`, options);
  if (!ok && currentDetailId === jobId) {
    const message = friendlyError(data.error?.code, data.error?.message);
    actionError = { jobId, message, provider };
  }
  syncActionState(jobId);
  // 详情重建完才解除禁用，避免旧按钮在间隙里被再次点击
  const latest = await refreshDetail(jobId);
  pendingActions.delete(jobId);
  // 不依赖重建：服务已停止时 refreshDetail 拿不到任务，这里也要恢复按钮
  syncActionState(jobId);
  return { ok, latest };
}

// 按当前状态更新详情里的失败提示和按钮可用性
function syncActionState(jobId) {
  if (currentDetailId !== jobId) return;
  const container = document.getElementById("detail-content");
  const actions = container.querySelector(".detail-actions");
  if (!actions) return;
  container.querySelector(".action-error")?.remove();
  for (const el of actions.querySelectorAll("button, select")) {
    el.disabled = pendingActions.has(jobId);
  }
  if (actionError?.jobId === jobId) {
    const errEl = document.createElement("div");
    errEl.className = "detail-error action-error";
    errEl.setAttribute("role", "alert");
    const msg = document.createElement("p");
    msg.textContent = actionError.message;
    errEl.appendChild(msg);
    container.insertBefore(errEl, actions);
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
      body: JSON.stringify(
        selectedProvider() ? { input, provider: selectedProvider() } : { input }
      ),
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

// ── 文件上传 ──────────────────────────────────────────────────────────
let activeXhr = null; // 当前正在进行的上传 XHR

function setUploadBusy(busy) {
  const dropzone = document.getElementById("upload-dropzone");
  const submitBtn = document.getElementById("submit-btn");
  if (busy) {
    dropzone.classList.add("upload-busy");
    dropzone.setAttribute("aria-disabled", "true");
    submitBtn.disabled = true;
  } else {
    dropzone.classList.remove("upload-busy");
    dropzone.removeAttribute("aria-disabled");
    submitBtn.disabled = false;
  }
}

function showUploadProgress(filename) {
  const area = document.getElementById("upload-progress-area");
  const fnEl = document.getElementById("upload-filename");
  const pct = document.getElementById("upload-progress-pct");
  const bar = document.getElementById("upload-progress-bar");
  fnEl.textContent = filename;
  pct.textContent = "0%";
  bar.style.width = "0%";
  area.classList.remove("hidden");
}

function updateUploadProgress(percent) {
  const pct = document.getElementById("upload-progress-pct");
  const bar = document.getElementById("upload-progress-bar");
  pct.textContent = percent + "%";
  bar.style.width = percent + "%";
}

function hideUploadProgress() {
  document.getElementById("upload-progress-area").classList.add("hidden");
}

function showUploadError(msg) {
  const el = document.getElementById("upload-error");
  el.textContent = msg;
  el.classList.remove("hidden");
}

function clearUploadError() {
  const el = document.getElementById("upload-error");
  el.textContent = "";
  el.classList.add("hidden");
}

/** 客户端预检（扩展名、大小），返回错误字符串或 null */
function preCheckFile(file) {
  const { maxUploadMb, uploadExtensions } = uploadConfig;
  if (uploadExtensions) {
    const ext = file.name.split(".").pop().toLowerCase();
    if (!uploadExtensions.includes(ext)) {
      return "不支持的文件格式（" + ext + "），支持：" + uploadExtensions.join("、");
    }
  }
  if (maxUploadMb && file.size > maxUploadMb * 1024 * 1024) {
    return "文件超出大小限制（最大 " + maxUploadMb + " MB）";
  }
  return null;
}

async function uploadFile(file) {
  clearUploadError();
  if (!file) return;

  // 忽略多文件（只取第一个）时已在调用方处理；若用户拖入多个显示提示
  const preErr = preCheckFile(file);
  if (preErr) {
    showUploadError(preErr);
    return;
  }

  setUploadBusy(true);
  showUploadProgress(file.name);

  const xhr = new XMLHttpRequest();
  activeXhr = xhr;

  xhr.upload.onprogress = (e) => {
    if (e.lengthComputable) {
      updateUploadProgress(Math.round((e.loaded / e.total) * 100));
    }
  };

  const result = await new Promise((resolve) => {
    xhr.onload = () => resolve({ type: "load" });
    xhr.onerror = () => resolve({ type: "error" });
    xhr.onabort = () => resolve({ type: "abort" });

    const provider = selectedProvider();
    const uploadUrl = provider
      ? `/api/uploads?provider=${encodeURIComponent(provider)}`
      : "/api/uploads";
    xhr.open("POST", uploadUrl);
    xhr.setRequestHeader("Content-Type", "application/octet-stream");
    xhr.setRequestHeader("X-Filename", encodeURIComponent(file.name));
    xhr.send(file);
  });

  activeXhr = null;
  hideUploadProgress();
  setUploadBusy(false);

  if (result.type === "abort") {
    showUploadError("已取消上传");
    return;
  }

  if (result.type === "error") {
    showUploadError("网络错误，上传失败");
    return;
  }

  // load: check status
  let data;
  try {
    data = JSON.parse(xhr.responseText);
  } catch {
    showUploadError("服务器响应异常");
    return;
  }

  if (xhr.status !== 201) {
    const msg = friendlyError(data.error?.code, data.error?.message);
    showUploadError(msg);
    return;
  }

  // 成功：刷新任务列表并打开任务详情
  await loadJobList();
  openDetail(data.id);
}

function handleFilesChosen(files) {
  if (!files || files.length === 0) return;
  if (files.length > 1) {
    clearUploadError();
    // 只上传第一个，给出提示
    showUploadError("一次只能上传一个文件，已自动选取第一个");
  }
  uploadFile(files[0]);
}

// ── 初始化 ────────────────────────────────────────────────────────────
document.getElementById("submit-btn").addEventListener("click", submitJob);
document.getElementById("llm-provider-select")?.addEventListener("change", (e) => {
  try {
    localStorage.setItem(LLM_STORAGE_KEY, e.target.value);
  } catch {
    // 无法保存时忽略（如隐私模式）
  }
});

document.getElementById("url-input").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
    submitJob();
  }
});

document.getElementById("close-detail").addEventListener("click", closeDetail);

// ── 上传区事件绑定 ────────────────────────────────────────────────────
{
  const dropzone = document.getElementById("upload-dropzone");
  const fileInput = document.getElementById("upload-file-input");
  const cancelBtn = document.getElementById("upload-cancel-btn");

  // 点击或键盘激活打开文件选择器
  dropzone.addEventListener("click", () => {
    if (dropzone.getAttribute("aria-disabled") === "true") return;
    fileInput.value = "";
    fileInput.click();
  });
  dropzone.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      if (dropzone.getAttribute("aria-disabled") === "true") return;
      fileInput.value = "";
      fileInput.click();
    }
  });

  fileInput.addEventListener("change", () => {
    handleFilesChosen(fileInput.files);
  });

  // 拖放
  dropzone.addEventListener("dragover", (e) => {
    e.preventDefault();
    if (dropzone.getAttribute("aria-disabled") === "true") return;
    dropzone.classList.add("upload-dragover");
  });
  dropzone.addEventListener("dragleave", (e) => {
    // 仅在离开整个 dropzone 时移除高亮
    if (!dropzone.contains(e.relatedTarget)) {
      dropzone.classList.remove("upload-dragover");
    }
  });
  dropzone.addEventListener("drop", (e) => {
    e.preventDefault();
    dropzone.classList.remove("upload-dragover");
    if (dropzone.getAttribute("aria-disabled") === "true") return;
    handleFilesChosen(e.dataTransfer.files);
  });

  // 取消上传
  cancelBtn.addEventListener("click", () => {
    if (activeXhr) activeXhr.abort();
  });
}

// 初始加载
checkHealth();
loadJobList();

// 每 10 秒刷新任务列表（后台任务变化）
setInterval(loadJobList, 10000);
