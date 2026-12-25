/**
 * VidLens 前端主逻辑
 * 原生 ES 模块，无外部依赖，无 CDN。
 */

// ── 错误码友好提示 ────────────────────────────────────────────────────
const ERROR_MESSAGES = {
  INVALID_INPUT: "输入格式无效，请粘贴有效的视频链接",
  UNSUPPORTED_URL: "不支持该链接，目前仅支持 YouTube、X（Twitter）、抖音、B 站和微信视频号",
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
    // 204（删除成功）没有响应体
    if (resp.status === 204) return { ok: true, status: 204, data: {} };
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
      loadJobList(); // 列表里的模型名依赖这份数据
    }
    if (!data.llm_configured) {
      warnings.push(
        LLM_SETUP_HINTS[data.llm_provider] || LLM_SETUP_HINTS.claude
      );
    }

    showRemoteStatus(data.remote);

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

// 远程访问状态：只在本机页面显示（手机上打开的就是远程地址，无需提示）
function showRemoteStatus(remote) {
  const el = document.getElementById("remote-banner");
  if (!el) return;
  const isLocalPage = ["127.0.0.1", "localhost"].includes(location.hostname);
  el.classList.remove("remote-error");
  if (!isLocalPage || !remote || (!remote.enabled && !remote.error)) {
    el.classList.add("hidden");
    return;
  }
  if (remote.enabled) {
    el.textContent = "📱 远程访问已开启：在手机或其他电脑上打开 " + remote.url;
  } else {
    el.textContent = "远程访问未开启：" + remote.error;
    el.classList.add("remote-error");
  }
  el.classList.remove("hidden");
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
let confirmDeleteId = null; // 正在显示删除确认条的任务 ID
let versionsCache = null; // {jobId, ended, request}：打开时取一次，任务结束时再取一次
const ENDED_STATUSES = ["done", "failed", "cancelled"];
// 详情到这些状态就不再轮询；deleted 是任务返回 404 时的本地状态
const STOP_STATUSES = [...ENDED_STATUSES, "deleted"];

// 任务列表：每次「显示更多」加一页，自动刷新沿用当前数量
const PAGE_SIZE = 50;
let jobLimit = PAGE_SIZE;
let listRequestSeq = 0;
let listRenderedSeq = 0;

async function loadJobList() {
  const seq = ++listRequestSeq;
  const { ok, data } = await apiFetch(`/api/jobs?limit=${jobLimit}`);
  // 丢弃晚到的旧响应，避免列表缩回去或让删掉的任务重新出现
  if (!ok || seq < listRenderedSeq) return;
  listRenderedSeq = seq;

  document
    .getElementById("show-more")
    .classList.toggle("hidden", !(data.total > (data.jobs || []).length));

  const container = document.getElementById("jobs-list");
  const jobs = data.jobs || [];

  // 焦点在卡片上时，重绘后放回同一任务的卡片
  const focusedId = container.contains(document.activeElement)
    ? document.activeElement.dataset.jobId
    : null;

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
    if (job.id === focusedId) card.focus({ preventScroll: true });
  }
}

function buildJobCard(job) {
  const card = document.createElement("div");
  card.className = `job-card status-${job.status}`;
  card.dataset.jobId = job.id;
  // 卡片内只有文字和进度条，整张卡片当按钮用，读屏名称取自这些文字
  card.setAttribute("role", "button");
  card.tabIndex = 0;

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
  if (job.llm_provider) {
    meta.textContent += ` · ${providerName(job.llm_provider)}`;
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
  card.addEventListener("keydown", (e) => {
    if (e.key !== "Enter" && e.key !== " ") return;
    e.preventDefault(); // 空格不滚动页面
    if (e.repeat) return;
    openDetail(job.id);
    // 详情在列表之后，把焦点移过去，不必再 Tab 过其余卡片
    document.getElementById("detail-heading").focus();
  });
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
  if (confirmDeleteId !== jobId) confirmDeleteId = null;
  versionsCache = null;
  document.getElementById("job-detail").classList.remove("hidden");
  if (shownDetailId !== jobId) showDetailPlaceholder(jobId);
  const job = await refreshDetail(jobId);
  if (currentDetailId !== jobId) return; // 已切走，不为旧任务发起轮询
  // 已结束的任务不再轮询：避免重绘清掉用户在重试下拉框里的选择
  if (!job || !STOP_STATUSES.includes(job.status)) {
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
  confirmDeleteId = null;
  versionsCache = null;
  clearPollTimers();
  // 清掉内容，重新打开时不闪现旧的确认条和按钮
  document.getElementById("detail-content").replaceChildren();
  shownDetailId = null;
}

// issue 10: 清理所有轮询计时器
function clearPollTimers() {
  for (const id of Object.keys(pollTimers)) {
    clearTimeout(pollTimers[id]);
    delete pollTimers[id];
  }
}

// 任务已在别处删除：换掉详情内容，停止轮询
function showDeleted(jobId) {
  clearPollTimers();
  versionsCache = null;
  actionError = null;
  confirmDeleteId = null;
  const el = document.createElement("p");
  el.className = "detail-status";
  el.setAttribute("role", "alert");
  el.textContent = "任务已被删除";
  document.getElementById("detail-content").replaceChildren(el);
  shownDetailId = jobId;
  loadJobList();
}

// issue 6: 轮询出错时继续，显示连接中断提示
// issue 10: 每个 jobId 独立计时器，await 后检查 currentDetailId
function schedulePoll(jobId) {
  if (pollTimers[jobId]) clearTimeout(pollTimers[jobId]);
  pollTimers[jobId] = setTimeout(async () => {
    if (currentDetailId !== jobId) return;
    let job = null;
    try {
      const { ok, status, data } = await apiFetch(`/api/jobs/${jobId}`);
      if (currentDetailId !== jobId) return; // issue 10: 切换后丢弃
      if (status === 404) {
        showDeleted(jobId);
        return;
      }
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

    // 以重绘时拿到的状态为准，否则任务刚结束时还会多轮询一次、清掉详情里的操作
    const latest = await refreshDetail(jobId);
    if (currentDetailId !== jobId) return; // issue 10: 再次检查
    await loadJobList();

    // latest 为 null 表示重绘没拿到任务：页面还是旧内容，继续轮询
    if (!latest || !STOP_STATUSES.includes(latest.status)) {
      schedulePoll(jobId);
    } else {
      delete pollTimers[jobId];
    }
  }, 1500);
}

async function refreshDetail(jobId) {
  const { ok, status, data: job } = await apiFetch(`/api/jobs/${jobId}`);
  if (currentDetailId !== jobId) return null; // 已切换任务时不渲染
  if (status === 404) {
    showDeleted(jobId);
    return { status: "deleted" };
  }
  if (!ok) return null;

  const container = document.getElementById("detail-content");
  const focusedVersion = container.contains(document.activeElement)
    ? document.activeElement.dataset.versionId
    : null;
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

  // 视频号视频无法下载，实际分析的是 B 站同款：说明来源，便于核对是不是同一条
  if (job.platform === "weixin_channels" && job.meta?.url?.startsWith("https://www.bilibili.com/")) {
    const sourceEl = document.createElement("p");
    sourceEl.className = "detail-provider";
    sourceEl.append("视频来源：B 站上同一作者的同款视频 ");
    const link = document.createElement("a");
    link.href = job.meta.url;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    link.textContent = "打开核对";
    sourceEl.appendChild(link);
    info.appendChild(sourceEl);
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

  if (job.status === "done") addReanalyzeControls(actions, job);

  const ended = ENDED_STATUSES.includes(job.status);
  let deleteBtn = null;
  if (ended) {
    deleteBtn = document.createElement("button");
    deleteBtn.className = "btn btn-danger-outline delete-btn";
    deleteBtn.textContent = "删除";
    deleteBtn.setAttribute("aria-expanded", "false");
    actions.appendChild(deleteBtn);
  } else {
    // 任务又在运行（如已在别处重试）：收起确认条
    confirmDeleteId = null;
  }

  container.appendChild(actions);
  if (deleteBtn) {
    deleteBtn.addEventListener("click", () => {
      if (confirmDeleteId === jobId) return;
      confirmDeleteId = jobId;
      showDeleteConfirm(jobId, deleteBtn).querySelector(".delete-back").focus();
    });
    if (confirmDeleteId === jobId) showDeleteConfirm(jobId, deleteBtn);
  }
  syncActionState(jobId);
  addVersions(container, jobId, ended, focusedVersion);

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

// 已完成的任务：换一个模型重新分析，生成新任务
function addReanalyzeControls(actions, job) {
  let select = null;
  if (llmState.providers.length > 0) {
    select = document.createElement("select");
    select.className = "llm-select";
    select.setAttribute("aria-label", "重新分析使用的分析模型");
    const own = job.llm_provider || llmState.defaultProvider;
    const other = llmState.providers.find((p) => p.configured && p.id !== own);
    const chosen = actionError?.jobId === job.id ? actionError.provider : null;
    fillProviderSelect(select, chosen || other?.id || own);
    actions.appendChild(select);
  }
  const button = document.createElement("button");
  button.className = "btn btn-primary reanalyze-btn";
  button.textContent = "重新分析";
  button.addEventListener("click", async () => {
    const options = { method: "POST" };
    if (select?.value) options.body = JSON.stringify({ provider: select.value });
    // 按钮禁用后焦点会丢，所以先记下来
    const hadFocus = actions.contains(document.activeElement);
    const { ok } = await runJobAction(job.id, "reanalyze", options, select?.value, async (created) => {
      await loadJobList();
      // 请求期间已切到别的任务或关闭详情时，不抢走当前视图
      if (currentDetailId !== job.id) return;
      const moveFocus = hadFocus && focusLeftInDetail();
      openDetail(created.id);
      if (moveFocus) document.getElementById("detail-heading").focus();
    });
    if (!ok && currentDetailId === job.id && hadFocus && focusLeftInDetail()) {
      document.querySelector("#detail-content .reanalyze-btn")?.focus();
    }
  });
  actions.appendChild(button);
}

// 焦点仍在详情里（或因元素被禁用、替换而落到 body）：用户没有移到别处
function focusLeftInDetail() {
  const el = document.activeElement;
  return !el || el === document.body || document.getElementById("detail-content").contains(el);
}

// 删除前的页面内确认条
function showDeleteConfirm(jobId, deleteBtn) {
  const box = document.createElement("div");
  box.className = "delete-confirm";
  box.setAttribute("role", "alertdialog");
  box.setAttribute("aria-labelledby", "delete-confirm-title");
  box.setAttribute("aria-describedby", "delete-confirm-text");

  const title = document.createElement("p");
  title.id = "delete-confirm-title";
  title.className = "delete-confirm-title";
  title.textContent = "删除这个任务？";
  const text = document.createElement("p");
  text.id = "delete-confirm-text";
  text.textContent = "将删除它的文档、截图与保留的视频，删除后不可恢复。";

  const confirmBtn = document.createElement("button");
  confirmBtn.className = "btn btn-danger delete-ok";
  confirmBtn.textContent = "确认删除";
  const backBtn = document.createElement("button");
  backBtn.className = "btn btn-secondary delete-back";
  backBtn.textContent = "返回";
  const row = document.createElement("div");
  row.className = "delete-confirm-actions";
  row.append(confirmBtn, backBtn);
  box.append(title, text, row);

  const dismiss = () => {
    if (pendingActions.has(jobId)) return;
    confirmDeleteId = null;
    if (actionError?.jobId === jobId) actionError = null;
    box.remove();
    deleteBtn.setAttribute("aria-expanded", "false");
    syncActionState(jobId);
    deleteBtn.focus();
  };
  backBtn.addEventListener("click", dismiss);
  box.addEventListener("keydown", (e) => {
    if (e.key === "Escape") dismiss();
  });
  confirmBtn.addEventListener("click", () => deleteJob(jobId));

  deleteBtn.setAttribute("aria-expanded", "true");
  deleteBtn.closest(".detail-actions").after(box);
  return box;
}

async function deleteJob(jobId) {
  const { ok, latest } = await runJobAction(jobId, "", { method: "DELETE" }, undefined, async () => {
    if (currentDetailId === jobId) {
      closeDetail();
      // 详情里的焦点元素已消失，移到任务列表标题
      document.getElementById("jobs-heading").focus();
    }
    await loadJobList();
  });
  if (ok || currentDetailId !== jobId) return;
  document.querySelector("#detail-content .delete-ok")?.focus();
  // 删除被拒且任务实际在运行时，继续轮询
  if (["queued", "running"].includes(latest?.status)) schedulePoll(jobId);
}

// 同一视频的其他分析版本；不阻塞详情的其余部分
function addVersions(container, jobId, ended, focusedVersion) {
  const section = document.createElement("div");
  section.className = "detail-versions hidden";
  container.appendChild(section);

  if (versionsCache?.jobId !== jobId || versionsCache.ended !== ended) {
    versionsCache = { jobId, ended, request: apiFetch(`/api/jobs/${jobId}/versions`) };
  }
  const cache = versionsCache;
  cache.request.then(({ ok, data }) => {
    if (!ok) {
      // 已结束的任务下次重绘再取；运行中的不逐次重试，结束时反正会再取
      if (ended && versionsCache === cache) versionsCache = null;
      return;
    }
    if (currentDetailId !== jobId || !section.isConnected) return;
    cache.jobs = data.jobs || [];
    renderVersions(section, jobId, cache.jobs);
    // 详情重绘前焦点在某个版本按钮上：放回去
    if (focusedVersion && document.activeElement === document.body) {
      section.querySelector(`[data-version-id="${CSS.escape(focusedVersion)}"]`)?.focus({ preventScroll: true });
    }
  });
}

// 原地更新版本按钮：保留已有节点，停在上面的焦点不丢
function renderVersions(section, jobId, jobs) {
  const others = jobs.filter((v) => v.id !== jobId);
  const hadFocus = section.contains(document.activeElement);

  if (!section.firstChild) {
    const heading = document.createElement("h3");
    heading.textContent = "其他版本";
    section.append(heading, document.createElement("ul"));
  }
  const list = section.querySelector("ul");
  const buttons = new Map(
    [...list.querySelectorAll(".version-item")].map((el) => [el.dataset.versionId, el])
  );
  // 先移除已删除的版本，剩下的顺序不变，不必挪动节点
  for (const [id, el] of buttons) {
    if (!others.some((v) => v.id === id)) el.parentElement.remove();
  }

  others.forEach((v, index) => {
    let button = buttons.get(v.id);
    if (!button) {
      button = document.createElement("button");
      button.type = "button";
      button.className = "btn btn-sm version-item";
      button.dataset.versionId = v.id;
      button.addEventListener("click", () => {
        document.getElementById("detail-heading").focus();
        openDetail(v.id);
      });
      const item = document.createElement("li");
      item.appendChild(button);
      list.insertBefore(item, list.children[index] || null);
    }
    const model = v.llm_provider ? providerName(v.llm_provider) : "默认模型";
    const created = new Date(v.created_at).toLocaleString("zh-CN");
    button.textContent = `${model} · ${created} · ${STATUS_NAMES[v.status] || v.status}`;
  });
  section.classList.toggle("hidden", others.length === 0);

  // 停着焦点的版本被删掉了
  if (hadFocus && !section.contains(document.activeElement)) {
    (list.querySelector(".version-item") || document.getElementById("detail-heading")).focus();
  }
}

// 随列表的定时刷新更新其他版本的状态；全部结束后不再请求
async function refreshVersions() {
  const cache = versionsCache;
  if (!cache || cache.jobId !== currentDetailId || cache.refreshing) return;
  const unfinished = (v) => v.id !== cache.jobId && !ENDED_STATUSES.includes(v.status);
  if (!cache.jobs?.some(unfinished)) return;

  cache.refreshing = true;
  const result = await apiFetch(`/api/jobs/${cache.jobId}/versions`);
  cache.refreshing = false;
  // 期间切换、关闭或重新取过版本列表则丢弃；其余失败保留旧内容
  if (versionsCache !== cache || currentDetailId !== cache.jobId) return;
  if (result.status === 404) versionsCache = null; // 当前任务已在别处删除，不再请求
  if (!result.ok) return;
  cache.jobs = result.data.jobs || [];
  cache.request = Promise.resolve(result); // 之后的重绘用新数据
  const section = document.querySelector("#detail-content .detail-versions");
  if (section) renderVersions(section, cache.jobId, cache.jobs);
}

// 发送取消 / 重试请求并刷新详情，返回请求是否成功和最新任务；失败原因记入 actionError
// 重新分析和删除也走这里：传 onSuccess 时，成功后交给它处理，不再重绘原任务
async function runJobAction(jobId, action, options, provider, onSuccess) {
  actionError = null;
  pendingActions.add(jobId);
  syncActionState(jobId);
  const path = action ? `/api/jobs/${jobId}/${action}` : `/api/jobs/${jobId}`;
  const { ok, data } = await apiFetch(path, options);
  if (ok && onSuccess) {
    try {
      await onSuccess(data);
    } finally {
      pendingActions.delete(jobId);
      syncActionState(jobId);
    }
    return { ok, latest: null };
  }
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
  for (const el of container.querySelectorAll(
    ".detail-actions button, .detail-actions select, .delete-confirm button"
  )) {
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

document.getElementById("show-more").addEventListener("click", async (e) => {
  const button = e.target;
  const hadFocus = document.activeElement === button;
  const shown = document.querySelectorAll(".job-card").length;
  button.disabled = true;
  jobLimit += PAGE_SIZE;
  await loadJobList();
  button.disabled = false;
  const focused = document.activeElement;
  if (!hadFocus || (focused && focused !== document.body && focused !== button)) return;
  if (!button.classList.contains("hidden")) {
    button.focus();
    return;
  }
  // 按钮没了：移到新增的第一张卡片
  const card = document.querySelectorAll(".job-card")[shown];
  card?.focus({ preventScroll: true });
});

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
setInterval(() => {
  loadJobList();
  refreshVersions();
}, 10000);
