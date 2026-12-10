(() => {
  "use strict";

  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));

  const PAGE_META = {
    sessions: {
      eyebrow: "WORKSPACE / SESSIONS",
      title: "会话",
      subtitle: "按项目组织任务；每个项目可以有多个会话",
    },
    task: {
      eyebrow: "WORKSPACE / NEW SESSION",
      title: "新建任务",
      subtitle: "填写现有资源，Agent 自动选择 PRD / 源码 / 网址 / 程序处理路径",
    },
    chat: {
      eyebrow: "PROJECT / SESSION",
      title: "会话",
      subtitle: "告诉 Agent 你想在当前项目里完成什么",
    },
    settings: {
      eyebrow: "WORKSPACE / SETTINGS",
      title: "设置",
      subtitle: "模型、协议、API Key、后台浏览器与数据库",
    },
    run: {
      eyebrow: "WORKSPACE / LIVE RUN",
      title: "运行",
      subtitle: "后台执行，不影响你使用其他应用",
    },
  };

  const PROVIDER_LABELS = {
    cloud: "云端 API",
    ollama: "Ollama",
    lmstudio: "LM Studio",
    vllm: "vLLM",
    offline: "离线模式",
  };

  const PROTOCOL_LABELS = {
    chat: "OpenAI Chat",
    responses: "OpenAI Responses",
    anthropic: "Anthropic Messages",
    gemini: "Google Gemini",
  };

  const PICK_TARGETS = {
    prd: "#task-prd",
    source: "#task-source",
    program: "#task-program",
    cwd: "#task-cwd",
    operation: "#task-operation",
    seed: "#task-seed",
    runs: "#s-runs",
  };

  const state = {
    booted: false,
    booting: false,
    eventsBound: false,
    page: "sessions",
    sessions: [],
    projects: [],
    selectedProject: "",
    config: {},
    ai: { ready: false, message: "AI 模型尚未配置" },
    home: "",
    currentTaskId: null,
    currentSession: null,
    chatSessionId: "",
    chatSession: null,
    chatPolling: false,
    chatSending: false,
    chatAutoSaveDone: false,
    protocol: "chat",
    run: null,
    polling: false,
    autoSaveDone: false,
    settingsDirty: false,
    lastLogKey: "",
    runStartedAt: 0,
    runSessionName: "",
    modalResolver: null,
    modalMode: "confirm",
  };

  const icon = (name) => `<svg class="icon"><use href="#i-${name}"/></svg>`;

  function esc(value) {
    return String(value ?? "").replace(/[&<>"']/g, (char) => ({
      "&": "&amp;",
      "<": "&lt;",
      ">": "&gt;",
      '"': "&quot;",
      "'": "&#39;",
    }[char]));
  }

  function text(selector) {
    return $(selector)?.textContent ?? "";
  }

  function value(selector) {
    return ($(selector)?.value ?? "").trim();
  }

  function setValue(selector, next) {
    const node = $(selector);
    if (node) node.value = next ?? "";
  }

  function setChecked(selector, checked) {
    const node = $(selector);
    if (node) node.checked = Boolean(checked);
  }

  function setSelect(selector, next) {
    const node = $(selector);
    if (!node) return;
    const target = String(next ?? "").trim();
    if (target && !Array.from(node.options).some((option) => option.value === target)) {
      const option = document.createElement("option");
      option.value = target;
      option.textContent = target;
      node.appendChild(option);
    }
    node.value = target || node.options[0]?.value || "";
  }

  function errorText(error) {
    return String(error?.message || error || "未知错误");
  }

  function api() {
    return window.pywebview?.api;
  }

  async function call(method, ...args) {
    const bridge = api();
    if (!bridge || typeof bridge[method] !== "function") {
      throw new Error("桌面桥接尚未就绪，请稍后重试");
    }
    return await bridge[method](...args);
  }

  function formatDate(raw) {
    if (!raw) return "—";
    const date = new Date(raw);
    if (Number.isNaN(date.getTime())) return String(raw).slice(0, 16).replace("T", " ");
    const now = new Date();
    const options = {
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
    };
    if (date.getFullYear() !== now.getFullYear()) options.year = "numeric";
    return date.toLocaleString("zh-CN", options);
  }

  function statusMeta(status) {
    const raw = String(status || "").toLowerCase();
    if (raw === "running") return { cls: "running", label: "运行中" };
    if (["completed", "success", "succeeded", "done"].includes(raw)) {
      return { cls: "done", label: "已完成" };
    }
    if (["failed", "error"].includes(raw)) return { cls: "failed", label: "失败" };
    if (["partial", "warning"].includes(raw)) return { cls: "partial", label: "部分完成" };
    return { cls: "idle", label: "待运行" };
  }

  function isSuccessStatus(status) {
    return ["completed", "success", "succeeded", "done"].includes(String(status || "").toLowerCase());
  }

  function isFailedStatus(status) {
    return ["failed", "error"].includes(String(status || "").toLowerCase());
  }

  function sessionById(sessionId) {
    return state.sessions.find((session) => session.id === sessionId) || null;
  }

  function replaceSession(session) {
    const index = state.sessions.findIndex((item) => item.id === session.id);
    if (index >= 0) state.sessions[index] = session;
    else state.sessions.unshift(session);
  }

  function currentProject() {
    return state.projects.find((project) => project.name === state.selectedProject) || null;
  }

  function projectSessions(name = state.selectedProject) {
    return (state.sessions || []).filter((session) => session.project === name);
  }

  function setSelectedProject(name) {
    if (name && !state.projects.some((project) => project.name === name)) return;
    state.selectedProject = name || "";
    try {
      if (state.selectedProject) localStorage.setItem("spec2manual.project", state.selectedProject);
      else localStorage.removeItem("spec2manual.project");
    } catch (error) {
      // localStorage can be unavailable in private webviews; selection still works in memory.
    }
    renderProjects();
    renderSessions();
    updatePageHeader();
    updateTaskProjectContext();
  }

  function selectInitialProject() {
    let saved = "";
    try {
      saved = localStorage.getItem("spec2manual.project") || "";
    } catch (error) {
      saved = "";
    }
    const exists = state.projects.some((project) => project.name === saved);
    state.selectedProject = exists ? saved : (state.projects[0]?.name || "");
  }

  /* ------------------------------------------------------------------ boot */
  function bridgeReady() {
    return typeof window.pywebview?.api?.get_initial_state === "function";
  }

  function waitForBridge() {
    const started = Date.now();
    let retries = 0;
    const tick = async () => {
      if (state.booted) return;
      if (bridgeReady()) {
        await boot();
        if (state.booted) return;
      }
      retries += 1;
      if (Date.now() - started > 15000 || retries > 150) {
        const label = $("#boot")?.querySelector("span");
        if (label) label.textContent = "桌面桥接未就绪，请重新打开应用";
        return;
      }
      setTimeout(tick, 100);
    };
    tick();
  }

  async function boot() {
    if (state.booted || state.booting) return;
    state.booting = true;
    if (!state.eventsBound) {
      bindEvents();
      state.eventsBound = true;
    }
    try {
      const data = await call("get_initial_state");
      applyState(data, { initial: true });
      state.booted = true;
      $("#boot")?.classList.add("hidden");
    } catch (error) {
      const label = $("#boot")?.querySelector("span");
      if (label) label.textContent = `启动失败：${errorText(error)}，正在重试…`;
    } finally {
      state.booting = false;
    }
  }

  function applyState(data, { initial = false } = {}) {
    state.sessions = Array.isArray(data.sessions) ? data.sessions : [];
    state.projects = Array.isArray(data.projects) ? data.projects : [];
    state.config = data.config || state.config || {};
    state.ai = data.ai || { ready: false, message: "AI 模型尚未配置" };
    state.home = data.home || state.home;
    if (data.run && (data.run.running || data.run.status !== "idle" || data.run.zip_path || data.run.session_id)) {
      state.run = data.run;
    }

    if (initial) selectInitialProject();
    if (!state.projects.some((project) => project.name === state.selectedProject)) {
      state.selectedProject = state.projects[0]?.name || "";
    }

    renderProjects();
    renderSessions();
    renderAi();
    renderHeaderRun();

    if (initial) {
      fillSettings(state.config);
      resetTaskForm();
      if (state.run?.running) {
        prepareRunPage(state.currentSession?.name || state.run.session_name || "");
        renderRunSnapshot(state.run);
        startPolling();
      } else if (state.run) {
        renderRunSnapshot(state.run);
      }
      showPage("sessions");
      const main = $("#main");
      if (main) main.scrollTop = 0;
    }
  }

  /* ------------------------------------------------------------------ navigation */
  async function navigate(page) {
    if (page === "task") {
      if (!currentProject()) {
        const project = await addProject();
        if (!project) return;
      }
      openTask(null);
      return;
    }
    showPage(page);
    if (page === "sessions") refreshData(true);
  }

  function showPage(page) {
    if (!PAGE_META[page]) return;
    state.page = page;
    document.body.classList.toggle("chat-mode", page === "chat");
    $$(".page").forEach((node) => node.classList.toggle("active", node.id === `page-${page}`));
    $$(".nav-item").forEach((node) => node.classList.toggle("active", node.dataset.page === page));
    updatePageHeader();
    $("#main")?.scrollTo({ top: 0, behavior: "smooth" });
  }

  function updatePageHeader() {
    const project = currentProject();
    let eyebrow = PAGE_META[state.page]?.eyebrow || "WORKSPACE";
    let title = PAGE_META[state.page]?.title || "";
    let subtitle = PAGE_META[state.page]?.subtitle || "";
    if (state.page === "sessions") {
      if (project) {
        const count = projectSessions(project.name).length;
        eyebrow = "PROJECT / SESSIONS";
        title = project.name;
        subtitle = `${count} 个会话${project.path ? ` · ${project.path}` : " · 未绑定文件夹"}`;
      } else {
        eyebrow = "WORKSPACE / PROJECTS";
        title = "项目";
        subtitle = "选择项目文件夹，开始第一个会话";
      }
    } else if (state.page === "task") {
      eyebrow = "PROJECT / NEW SESSION";
      title = state.currentTaskId ? "编辑会话" : "新建会话";
      subtitle = project
        ? `项目：${project.name}${project.path ? ` · ${project.path}` : ""}`
        : "请先选择项目文件夹";
    } else if (state.page === "chat") {
      const session = state.chatSession;
      eyebrow = "PROJECT / CHAT";
      title = session?.name || "会话";
      subtitle = project
        ? `${project.name}${project.path ? ` · ${project.path}` : ""}`
        : "选择一个项目开始对话";
    }
    $("#page-eyebrow").textContent = eyebrow;
    $("#page-title").textContent = title;
    $("#page-subtitle").textContent = subtitle;
    document.title = `${title} · Spec2Manual Agent`;
  }

  /* ------------------------------------------------------------------ AI state */
  function renderAi() {
    const ai = state.ai || {};
    const ready = Boolean(ai.ready);
    const message = ai.message || "AI 模型尚未配置";
    const model = ai.model || "未选择模型";
    const protocol = PROTOCOL_LABELS[ai.protocol] || ai.protocol || "chat";

    const pill = $("#ai-pill");
    const dot = $("#ai-pill-dot");
    if (pill) {
      pill.classList.toggle("ready", ready);
      pill.classList.toggle("warn", !ready);
    }
    if (dot) dot.className = `status-dot ${ready ? "ready" : "warn"}`;
    const pillText = $("#ai-pill-text");
    if (pillText) {
      pillText.textContent = ready ? `已连接 · ${model}` : "模型未配置";
      pillText.title = ready ? `${model} · ${protocol}` : message;
    }

    const banner = $("#ai-banner");
    if (banner) banner.classList.toggle("hidden", ready);
    const bannerText = $("#ai-banner-text");
    if (bannerText && !ready) {
      bannerText.textContent = `${message}。请先在设置中完成模型配置并测试连接。`;
      bannerText.title = message;
    }

    const sideDot = $("#side-ai-dot");
    if (sideDot) sideDot.className = `status-dot ${ready ? "ready" : "warn"}`;
    const sideLabel = $("#side-ai-label");
    if (sideLabel) sideLabel.textContent = ready ? "规划模型已连接" : "模型未配置";
    const sideModel = $("#side-ai-model");
    if (sideModel) {
      sideModel.textContent = ready ? `${model} · ${protocol}` : "点击配置 AI 连接";
      sideModel.title = ready ? `${model} · ${protocol}` : message;
    }

    const badge = $("#task-ai-badge");
    if (badge) {
      badge.textContent = ready ? "已连接" : "未配置";
      badge.className = `tiny-badge ${ready ? "ready" : "warn"}`;
    }
    const taskModel = $("#task-ai-model");
    if (taskModel) {
      taskModel.textContent = ready ? model : "尚未配置可用模型";
      taskModel.title = ready ? model : message;
    }
    const taskNote = $("#task-ai-note");
    if (taskNote) {
      taskNote.textContent = ready
        ? `${protocol} · ${ai.base_url || "已保存连接"}。任务启动前会再次校验。`
        : `${message}。任务不会在 AI 未就绪时启动。`;
    }

    const hint = $("#settings-ai-hint");
    if (hint) {
      hint.textContent = ready
        ? `当前：${model} · ${protocol}`
        : `尚未就绪：${message}`;
      hint.title = ready ? "" : message;
    }
    updateConnectionAside();
  }

  /* ------------------------------------------------------------------ projects */
  function renderProjects() {
    const list = $("#project-list");
    if (!list) return;
    if (!state.projects.length) {
      list.innerHTML = '<div class="project-list-empty">还没有项目<br>点击上方 + 选择项目文件夹</div>';
      return;
    }
    list.innerHTML = state.projects.map((project) => {
      const active = project.name === state.selectedProject ? " active" : "";
      const count = project.session_count ?? projectSessions(project.name).length;
      const path = project.path || "";
      return `
        <div class="project-item${active}" title="${esc(path || project.name)}">
          <button type="button" class="project-select" data-project="${esc(project.name)}">
            <span class="project-folder">${icon("folder")}</span>
            <span class="project-name">${esc(project.name)}</span>
            <span class="project-count">${count}</span>
          </button>
          <button type="button" class="project-edit" data-edit-project="${esc(project.name)}" title="重命名项目">
            ${icon("edit")}
          </button>
        </div>`;
    }).join("");
  }

  async function addProject() {
    let path = "";
    try {
      path = await call("choose_file", "dir");
    } catch (error) {
      toast(errorText(error), "error", "打开文件夹失败");
      return null;
    }
    if (!path) return null;
    try {
      const response = await call("add_project", path);
      if (!response?.ok || !response.project) throw new Error(response?.error || "添加项目失败");
      state.projects = response.projects || state.projects;
      state.sessions = response.sessions || state.sessions;
      setSelectedProject(response.project.name);
      if (state.page !== "sessions") showPage("sessions");
      toast(`项目「${response.project.name}」已加入`, "success", "项目已添加");
      return response.project;
    } catch (error) {
      toast(errorText(error), "error", "添加项目失败");
      return null;
    }
  }

  async function renameProject(name) {
    const next = await showPrompt({
      title: "重命名项目",
      message: "项目名称只影响工作台归档，不会修改磁盘文件夹。",
      value: name,
      placeholder: "输入项目名称",
      confirmText: "保存",
      tone: "warn",
    });
    if (!next || next === name) return;
    try {
      const response = await call("rename_project", name, next);
      if (!response?.ok) throw new Error(response?.error || "重命名失败");
      state.projects = response.projects || state.projects;
      state.sessions = response.sessions || state.sessions;
      setSelectedProject(response.project?.name || next);
      renderProjects();
      renderSessions();
      updateTaskProjectContext();
      toast("项目已重命名", "success");
    } catch (error) {
      toast(errorText(error), "error", "重命名失败");
    }
  }

  /* ------------------------------------------------------------------ sessions */
  function renderSessions() {
    const project = currentProject();
    const sessions = project ? projectSessions(project.name) : [];
    const stats = $("#sessions-stats");
    const projectEmpty = $("#project-empty");
    const card = $("#sessions-card");
    const table = $("#session-table");
    const empty = $("#session-empty");
    const body = $("#session-body");

    if (!project) {
      stats?.classList.add("hidden");
      card?.classList.add("hidden");
      projectEmpty?.classList.remove("hidden");
      if (body) body.innerHTML = "";
      const count = $("#session-count");
      if (count) count.textContent = "0 个会话";
      if (state.page === "sessions") updatePageHeader();
      return;
    }

    stats?.classList.remove("hidden");
    card?.classList.remove("hidden");
    projectEmpty?.classList.add("hidden");

    const completed = sessions.filter((session) => isSuccessStatus(session.status)).length;
    const latest = sessions[0]?.updated_at;
    const setStat = (selector, next) => {
      const node = $(selector);
      if (node) node.textContent = next;
    };
    setStat("#stat-sessions", String(sessions.length));
    setStat("#stat-completed", String(completed));
    setStat("#stat-projects", String(state.projects.length));
    setStat("#stat-last", latest ? formatDate(latest) : "—");
    setStat("#session-count", `${sessions.length} 个会话`);

    if (!body) return;
    if (!sessions.length) {
      table?.classList.add("hidden");
      empty?.classList.remove("hidden");
      body.innerHTML = "";
      updatePageHeader();
      return;
    }

    table?.classList.remove("hidden");
    empty?.classList.add("hidden");

    body.innerHTML = sessions.map((session) => {
      const status = statusMeta(session.status);
      const mode = session.mode_label || "未配置";
      const runLabel = session.run_id ? `run ${session.run_id}` : "尚未运行";
      const chatAction = `<button type="button" class="row-action primary" data-action="chat" data-id="${esc(session.id)}" title="打开会话">${icon("message")}</button>`;
      const openRunAction = session.run_dir
        ? `<button type="button" class="row-action" data-action="open-run" data-id="${esc(session.id)}" title="打开运行目录">${icon("folder")}</button>`
        : `<span class="row-action disabled" title="暂无运行目录">${icon("folder")}</span>`;
      const openZipAction = session.output_zip
        ? `<button type="button" class="row-action" data-action="open-zip" data-id="${esc(session.id)}" title="打开交付包">${icon("archive")}</button>`
        : `<span class="row-action disabled" title="暂无交付包">${icon("archive")}</span>`;
      return `
        <tr data-id="${esc(session.id)}" title="${esc(session.error || "")}">
          <td>
            <span class="session-name">${esc(session.name || "未命名会话")}</span>
            <span class="session-sub">${esc(runLabel)}</span>
          </td>
          <td><span class="mode-text" title="${esc(mode)}">${esc(mode)}</span></td>
          <td><span class="status-badge ${status.cls}"><i></i>${status.label}</span></td>
          <td><span class="time-cell">${esc(formatDate(session.updated_at))}</span></td>
          <td>
            <div class="row-actions">
              ${chatAction}
              <button type="button" class="row-action" data-action="edit" data-id="${esc(session.id)}" title="高级配置">${icon("edit")}</button>
              ${openRunAction}
              ${openZipAction}
              <button type="button" class="row-action danger" data-action="delete" data-id="${esc(session.id)}" title="删除会话">${icon("trash")}</button>
            </div>
          </td>
        </tr>`;
    }).join("");
    updatePageHeader();
  }

  async function handleSessionAction(action, sessionId) {
    const session = sessionById(sessionId);
    if (!session) return;
    if (action === "chat") {
      openChat(session);
    } else if (action === "run") {
      await startSession(session);
    } else if (action === "edit") {
      openTask(session);
    } else if (action === "open-run") {
      if (session.run_dir) await openPath(session.run_dir);
    } else if (action === "open-zip") {
      if (session.output_zip) await openPath(session.output_zip);
    } else if (action === "delete") {
      const ok = await showConfirm({
        title: "删除会话",
        message: `确定删除「${session.name}」？\n不会删除已生成的运行产物。`,
        confirmText: "删除",
        tone: "danger",
      });
      if (!ok) return;
      try {
        const response = await call("delete_session", session.id);
        state.sessions = state.sessions.filter((item) => item.id !== session.id);
        state.projects = response?.projects || state.projects;
        if (state.currentTaskId === session.id) resetTaskForm();
        renderProjects();
        renderSessions();
        toast("会话已删除", "success");
      } catch (error) {
        toast(errorText(error), "error");
      }
    }
  }

  /* ------------------------------------------------------------------ task */
  function updateTaskProjectContext() {
    const project = currentProject();
    const name = $("#task-project-name");
    const path = $("#task-project-path");
    const open = $("#task-open-project-btn");
    if (name) name.textContent = project?.name || "未选择项目";
    if (path) {
      path.textContent = project?.path || (project ? "未绑定文件夹" : "先从左侧选择一个项目文件夹");
      path.title = project?.path || "";
    }
    if (open) open.disabled = !project?.path;
  }

  function resetTaskForm() {
    state.currentTaskId = null;
    state.currentSession = null;
    setValue("#task-name", "");
    setValue("#task-prd", "");
    setValue("#task-source", currentProject()?.path || "");
    setValue("#task-url", "");
    setValue("#task-program", "");
    setValue("#task-program-args", "");
    setValue("#task-start", "");
    setValue("#task-cwd", "");
    setValue("#task-health", "");
    setValue("#task-operation", "");
    setValue("#task-seed", "");
    setValue("#task-dsn", state.config?.dsn || "");
    setSelect("#task-db-env", state.config?.environment || "test");
    setChecked("#task-allow", Boolean(state.config?.allow_writes));
    $("#task-eyebrow").textContent = "NEW SESSION";
    $("#task-heading").textContent = "配置本次会话";
    updateTaskProjectContext();
    updateModeLabel();
  }

  function openTask(session) {
    if (!session) {
      resetTaskForm();
    } else {
      state.currentTaskId = session.id;
      state.currentSession = session;
      setValue("#task-name", session.name || "");
      setValue("#task-prd", session.prd || "");
      setValue("#task-source", session.source_dir || currentProject()?.path || "");
      setValue("#task-url", session.url || "");
      setValue("#task-program", session.program || "");
      setValue("#task-program-args", (session.program_args || []).join(" "));
      setValue("#task-start", session.target_start_command || "");
      setValue("#task-cwd", session.target_cwd || "");
      setValue("#task-health", session.target_health_path || "");
      setValue("#task-operation", session.operation_path || "");
      setValue("#task-seed", session.seed_plan || "");
      setValue("#task-dsn", session.database_dsn || state.config?.dsn || "");
      setSelect("#task-db-env", session.database_environment || state.config?.environment || "test");
      setChecked("#task-allow", Boolean(session.database_allow_writes));
      $("#task-eyebrow").textContent = "EDIT SESSION";
      $("#task-heading").textContent = `编辑会话 · ${session.name}`;
      updateTaskProjectContext();
      updateModeLabel();
    }
    showPage("task");
  }

  function updateModeLabel() {
    const prd = value("#task-prd");
    const source = value("#task-source");
    const url = value("#task-url");
    const program = value("#task-program");
    let label = "尚未选择输入资源";
    if (program) label = "PRD + 桌面程序（Pillow 截屏）";
    else if (url) label = "PRD + 网址（后台 Playwright）";
    else if (source && prd) label = "PRD + 源码";
    else if (source) label = "仅源码（无运行入口时生成静态手册）";
    else if (prd) label = "仅 PRD（需要配置 target 或 URL）";
    const node = $("#task-mode");
    if (node) {
      node.textContent = label;
      node.title = label;
    }
  }

  function collectTask() {
    return {
      id: state.currentTaskId || "",
      project: state.selectedProject || state.currentSession?.project || "",
      name: value("#task-name") || "未命名会话",
      prd: value("#task-prd"),
      source_dir: value("#task-source"),
      url: value("#task-url"),
      program: value("#task-program"),
      program_args: value("#task-program-args"),
      operation_path: value("#task-operation"),
      seed_plan: value("#task-seed"),
      target_start_command: value("#task-start"),
      target_cwd: value("#task-cwd"),
      target_health_path: value("#task-health"),
      database_dsn: value("#task-dsn"),
      database_environment: value("#task-db-env") || "test",
      database_allow_writes: Boolean($("#task-allow")?.checked),
    };
  }

  async function saveTask(notify = true) {
    const payload = collectTask();
    if (!payload.project) {
      toast("请先从左侧选择一个项目文件夹", "warn", "还没有项目");
      return null;
    }
    try {
      const response = await call("save_session", payload);
      if (!response?.ok || !response.session) throw new Error(response?.error || "保存失败");
      const saved = response.session;
      state.currentTaskId = saved.id;
      state.currentSession = saved;
      state.projects = response.projects || state.projects;
      replaceSession(saved);
      if (state.chatSessionId === saved.id) state.chatSession = saved;
      renderProjects();
      renderSessions();
      if (notify) toast("会话已保存", "success", "保存成功");
      return saved;
    } catch (error) {
      toast(errorText(error), "error", "保存失败");
      return null;
    }
  }

  async function startTask() {
    if (!currentProject()) {
      toast("请先从左侧选择一个项目文件夹", "warn", "还没有项目");
      return;
    }
    const prd = value("#task-prd");
    const source = value("#task-source");
    if (!prd && !source) {
      toast("至少需要 PRD 或源码目录之一", "warn", "资源不足");
      $("#task-prd")?.focus();
      return;
    }
    if (!state.ai.ready) {
      showAiBlocked();
      return;
    }
    const button = $("#start-task-btn");
    button?.classList.add("loading");
    const saved = await saveTask(false);
    button?.classList.remove("loading");
    if (!saved) return;
    await startSession(saved);
  }

  async function startSession(session) {
    if (state.run?.running) {
      toast("已有任务正在运行，请等待完成", "warn");
      showPage("run");
      return;
    }
    if (!state.ai.ready) {
      showAiBlocked();
      return;
    }
    if (!session.prd && !session.source_dir) {
      toast("至少需要 PRD 或源码目录之一", "warn", "资源不足");
      return;
    }
    try {
      const response = await call("run_session", session.id);
      if (!response?.ok) {
        if (response?.ai_not_ready) {
          await refreshData(true);
          showAiBlocked();
        } else {
          toast(response?.error || "启动失败", "error", "无法启动");
        }
        return;
      }
      state.autoSaveDone = false;
      state.lastLogKey = "";
      session.status = "running";
      replaceSession(session);
      renderSessions();
      state.run = {
        running: true,
        status: "running",
        stage: "准备启动",
        session_id: session.id,
        started_at: new Date().toISOString(),
      };
      renderHeaderRun();
      prepareRunPage(session.name || "");
      showPage("run");
      startPolling();
      toast("任务已在后台启动", "success", "Agent 运行中");
    } catch (error) {
      toast(errorText(error), "error", "启动失败");
    }
  }

  function showAiBlocked() {
    showConfirm({
      title: "AI 模型尚未就绪",
      message: "当前没有可用的规划模型。未正确设置 AI 前不会启动任务，避免产出没有 AI 内容的手册。\n\n请先在设置中填写协议、地址、API Key 和模型，并点击「测试连接」。",
      confirmText: "去设置",
      cancelText: "稍后",
      tone: "warn",
    }).then((ok) => {
      if (ok) showPage("settings");
    });
  }

  /* ------------------------------------------------------------------ settings */
  function fillSettings(config) {
    config = config || {};
    setValue("#s-label", config.label || "");
    setSelect("#s-provider", config.provider || (config.offline ? "offline" : "cloud"));
    setProtocol(config.protocol || "chat");
    setValue("#s-base", config.base_url || "");
    setValue("#s-key", "");
    setValue("#s-extra-keys", "");
    setValue("#s-model", config.model || "");
    setValue("#s-models", (config.models || []).join(", "));
    setValue("#s-headers", config.headers || "");
    setChecked("#s-vision", Boolean(config.vision));
    setChecked("#s-json", config.json_mode !== false);
    setValue("#s-runs", config.runs_dir || "");
    setValue("#s-channel", config.browser_channel || "");
    setChecked("#s-headless", config.headless !== false);
    setValue("#s-dsn", config.dsn || "");
    setSelect("#s-env", config.environment || "test");
    setChecked("#s-allow", Boolean(config.allow_writes));
    $("#test-result").className = "test-result";
    $("#test-result").textContent = "尚未测试";
    $("#test-detail").classList.add("hidden");
    state.settingsDirty = false;
    updateProviderState();
    updateConnectionAside();
  }

  function setProtocol(protocol) {
    const next = ["chat", "responses", "anthropic", "gemini"].includes(protocol) ? protocol : "chat";
    state.protocol = next;
    $$("#protocol-group button").forEach((button) => {
      button.classList.toggle("active", button.dataset.protocol === next);
    });
    updateConnectionAside();
  }

  function updateProviderState() {
    const kind = $("#s-provider")?.value || "cloud";
    const offline = kind === "offline";
    ["#s-base", "#s-key", "#s-extra-keys", "#s-model", "#s-models", "#s-headers", "#test-ai-btn", "#fetch-models-btn"].forEach((selector) => {
      const node = $(selector);
      if (node) node.disabled = offline;
    });
    ["#s-vision", "#s-json"].forEach((selector) => {
      const node = $(selector);
      if (node) node.disabled = offline;
    });
    if (offline) {
      $("#test-result").className = "test-result";
      $("#test-result").textContent = "离线模式：不会调用模型";
      $("#test-detail").classList.add("hidden");
    } else if (text("#test-result") === "离线模式：不会调用模型") {
      $("#test-result").textContent = "尚未测试";
    }
    updateConnectionAside();
  }

  function updateConnectionAside() {
    const model = value("#s-model") || "—";
    const protocol = state.protocol || "chat";
    const base = value("#s-base") || "—";
    const kind = $("#s-provider")?.value || "cloud";
    const asideModel = $("#aside-model");
    if (asideModel) {
      asideModel.textContent = model;
      asideModel.title = model;
    }
    const asideProtocol = $("#aside-protocol");
    if (asideProtocol) asideProtocol.textContent = protocol;
    const asideBase = $("#aside-base");
    if (asideBase) {
      asideBase.textContent = base;
      asideBase.title = base;
    }
    const badge = $("#conn-badge");
    if (badge) {
      const offline = kind === "offline";
      const ready = Boolean(state.ai?.ready) && !offline;
      badge.textContent = offline ? "离线" : ready ? "已连接" : "未测试";
      badge.className = `tiny-badge ${ready ? "ready" : "warn"}`;
    }
  }

  function readSettings() {
    const models = value("#s-models")
      .replace(/\n/g, ",")
      .split(",")
      .map((item) => item.trim())
      .filter(Boolean);
    let model = value("#s-model");
    if (!model && models.length) model = models[0];
    return {
      label: value("#s-label"),
      provider: $("#s-provider")?.value || "cloud",
      protocol: state.protocol || "chat",
      base_url: value("#s-base"),
      api_key: $("#s-key")?.value?.trim() || "",
      api_keys_extra: $("#s-extra-keys")?.value?.trim() || "",
      model,
      models: models.join(", "),
      vision: Boolean($("#s-vision")?.checked),
      json_mode: Boolean($("#s-json")?.checked),
      headers: value("#s-headers"),
      runs_dir: value("#s-runs") || "runs",
      browser_channel: value("#s-channel"),
      headless: Boolean($("#s-headless")?.checked),
      dsn: value("#s-dsn"),
      environment: $("#s-env")?.value || "test",
      allow_writes: Boolean($("#s-allow")?.checked),
    };
  }

  async function testConnection() {
    const payload = readSettings();
    if (payload.provider === "offline") {
      toast("离线模式不会调用模型", "warn");
      return;
    }
    const button = $("#test-ai-btn");
    const label = $("#test-ai-label");
    const result = $("#test-result");
    const detail = $("#test-detail");
    button?.classList.add("loading");
    if (button) button.disabled = true;
    if (label) label.textContent = "测试中…";
    result.className = "test-result";
    result.textContent = "正在发送 8-token 连通性请求…";
    detail.classList.add("hidden");
    try {
      const response = await call("test_connection", payload);
      if (!response?.ok) throw new Error(response?.error || "连接失败");
      const latency = Math.round(Number(response.latency_ms || 0));
      result.className = "test-result ok";
      result.textContent = `✓ 连接成功 · ${latency} ms · ${response.model || payload.model}`;
      const usage = response.usage || {};
      const usageText = usage.total_tokens != null
        ? `${usage.total_tokens} tokens`
        : Object.keys(usage).length
          ? JSON.stringify(usage)
          : "—";
      detail.innerHTML = `
        <div><span>模型</span><b title="${esc(response.model || payload.model)}">${esc(response.model || payload.model)}</b></div>
        <div><span>协议</span><b>${esc(response.protocol || payload.protocol)}</b></div>
        <div><span>延迟</span><b>${latency} ms</b></div>
        <div><span>用量</span><b>${esc(usageText)}</b></div>`;
      detail.classList.remove("hidden");
      const hint = $("#settings-ai-hint");
      if (hint) hint.textContent = "测试通过，点击「保存设置」后生效";
      toast(`模型 ${response.model || payload.model} 连接成功（${latency} ms）`, "success", "连接测试通过");
    } catch (error) {
      result.className = "test-result bad";
      result.textContent = `✕ 连接失败：${errorText(error)}`;
      toast(errorText(error), "error", "连接测试失败");
    } finally {
      button?.classList.remove("loading");
      if (button) button.disabled = payload.provider === "offline";
      if (label) label.textContent = "测试连接";
    }
  }

  async function fetchModels() {
    const payload = readSettings();
    if (payload.provider === "offline") {
      toast("离线模式没有上游模型列表", "warn");
      return;
    }
    const button = $("#fetch-models-btn");
    button?.classList.add("loading");
    if (button) button.disabled = true;
    try {
      const response = await call("fetch_models", payload);
      if (!response?.ok) throw new Error(response?.error || "获取失败");
      const models = response.models || [];
      if (!models.length) {
        toast("上游没有返回模型，请检查协议、地址与 Key", "warn", "模型列表为空");
        return;
      }
      setValue("#s-models", models.join(", "));
      if (!value("#s-model")) setValue("#s-model", models[0]);
      updateConnectionAside();
      toast(`已获取 ${models.length} 个模型`, "success", "模型列表已更新");
    } catch (error) {
      toast(errorText(error), "error", "获取模型失败");
    } finally {
      button?.classList.remove("loading");
      if (button) button.disabled = payload.provider === "offline";
    }
  }

  async function saveSettings() {
    const button = $("#save-settings-btn");
    button?.classList.add("loading");
    try {
      const response = await call("save_settings", readSettings());
      if (!response?.ok) throw new Error(response?.error || "保存失败");
      state.config = response.config || state.config;
      state.ai = response.ai || { ready: false, message: "AI 模型尚未配置" };
      state.settingsDirty = false;
      renderAi();
      renderSessions();
      toast("设置已保存", "success", "配置已生效");
      if (!state.ai.ready) {
        setTimeout(() => {
          showConfirm({
            title: "设置已保存，但模型仍不可用",
            message: `${state.ai.message || "无法连接模型"}。\n\n任务启动会被阻止，请检查 Base URL、API Key、模型名和协议，或先启动本地模型服务。`,
            confirmText: "我知道了",
            hideCancel: true,
            tone: "warn",
          });
        }, 250);
      }
    } catch (error) {
      toast(errorText(error), "error", "保存设置失败");
    } finally {
      button?.classList.remove("loading");
    }
  }

  async function openPath(path) {
    if (!path) return;
    try {
      const response = await call("open_path", path);
      if (!response?.ok) throw new Error(response?.error || "无法打开路径");
    } catch (error) {
      toast(errorText(error), "error");
    }
  }

  async function pickPath(kind) {
    try {
      const selected = await call("choose_file", kind === "source" || kind === "cwd" || kind === "runs" ? "dir" : kind === "program" ? "program" : "file");
      if (!selected) return;
      const target = PICK_TARGETS[kind];
      if (target) {
        setValue(target, selected);
        if (kind === "prd" || kind === "source" || kind === "program") updateModeLabel();
      }
    } catch (error) {
      toast(errorText(error), "error", "选择文件失败");
    }
  }

  /* ------------------------------------------------------------------ chat */
  async function createChatSession() {
    if (state.chatSending) return;
    if (!currentProject()) {
      const project = await addProject();
      if (!project) return;
    }
    try {
      const response = await call("create_session", state.selectedProject);
      if (!response?.ok || !response.session) throw new Error(response?.error || "创建会话失败");
      state.projects = response.projects || state.projects;
      state.sessions.unshift(response.session);
      renderProjects();
      renderSessions();
      openChat(response.session);
    } catch (error) {
      toast(errorText(error), "error", "创建会话失败");
    }
  }

  function openChat(session) {
    if (!session) return;
    if (state.chatSessionId !== session.id) state.chatPolling = false;
    if (session.project && session.project !== state.selectedProject && state.projects.some((project) => project.name === session.project)) {
      state.selectedProject = session.project;
      renderProjects();
    }
    state.chatSessionId = session.id;
    state.chatSession = session;
    state.chatAutoSaveDone = false;
    showPage("chat");
    renderChat();
    if (session.status === "running") startChatPolling();
  }

  function chatStatusMeta(session) {
    const status = String(session?.status || "").toLowerCase();
    if (status === "running") return { cls: "running", label: "运行中" };
    if (["completed", "success", "succeeded", "done"].includes(status)) return { cls: "done", label: "已完成" };
    if (["failed", "error"].includes(status)) return { cls: "failed", label: "失败" };
    return { cls: "", label: session?.messages?.length ? "等待补充" : "待开始" };
  }

  function renderChat() {
    const session = state.chatSession;
    const project = currentProject();
    if (!session) return;
    const status = chatStatusMeta(session);
    const messages = session.messages || [];
    const running = session.status === "running";
    const statusNode = $("#chat-status");
    if (statusNode) {
      statusNode.textContent = status.label;
      statusNode.className = `chat-status ${status.cls}`;
    }
    const title = $("#chat-title");
    if (title) title.textContent = session.name || "会话";
    const subtitle = $("#chat-subtitle");
    if (subtitle) subtitle.textContent = project ? `${project.name}${project.path ? ` · ${project.path}` : ""}` : "选择一个项目开始对话";
    const projectName = $("#chat-project-name");
    if (projectName) projectName.textContent = project?.name || "当前项目";
    const projectPath = $("#chat-project-path");
    if (projectPath) {
      projectPath.textContent = project?.path || "未绑定项目文件夹";
      projectPath.title = project?.path || "";
    }

    const empty = $("#chat-empty");
    const messagesNode = $("#chat-messages");
    if (empty) empty.classList.toggle("hidden", messages.length > 0);
    if (messagesNode) {
      messagesNode.innerHTML = messages.map((message) => {
        const role = message.role === "user" ? "user" : "assistant";
        const kind = message.kind || "message";
        const avatar = role === "user" ? "message" : "spark";
        return `
          <div class="chat-msg ${role} ${kind}">
            <span class="chat-msg-avatar">${icon(avatar)}</span>
            <div class="chat-msg-content">
              <div class="chat-bubble">${esc(message.content || "")}</div>
              <div class="chat-msg-meta">${esc(formatDate(message.created_at))}</div>
            </div>
          </div>`;
      }).join("");
    }

    const typing = $("#chat-typing");
    if (typing) typing.classList.toggle("hidden", !state.chatSending);
    const runStrip = $("#chat-run-strip");
    if (runStrip) {
      const visible = running || Boolean(state.run?.running && state.run?.session_id === session.id);
      runStrip.classList.toggle("hidden", !visible);
      if (visible) {
        const stage = $("#chat-run-stage");
        if (stage) stage.textContent = state.run?.stage || "任务运行中…";
        const pulse = $("#chat-run-pulse");
        if (pulse) pulse.className = "pulse";
      }
    }
    const saveButton = $("#chat-save-btn");
    if (saveButton) saveButton.disabled = !session.output_zip;
    const input = $("#chat-input");
    const send = $("#chat-send-btn");
    if (input) input.disabled = running || state.chatSending;
    if (send) send.disabled = running || state.chatSending;
    if (messages.length && state.page === "chat") {
      const body = $(".chat-body");
      if (body) body.scrollTop = body.scrollHeight;
    }
  }

  function autoResizeChatInput() {
    const input = $("#chat-input");
    if (!input) return;
    input.style.height = "auto";
    input.style.height = `${Math.min(input.scrollHeight, 150)}px`;
  }

  async function sendChat() {
    const input = $("#chat-input");
    const text = (input?.value || "").trim();
    if (!text || state.chatSending || !state.chatSession) return;
    if (state.chatSession.status === "running") {
      toast("任务正在运行，请等待完成", "warn");
      return;
    }
    if (!state.ai.ready) {
      showAiBlocked();
      return;
    }
    state.chatSending = true;
    const optimistic = {
      role: "user",
      content: text,
      kind: "message",
      created_at: new Date().toISOString(),
    };
    state.chatSession = {
      ...state.chatSession,
      messages: [...(state.chatSession.messages || []), optimistic],
    };
    if (input) input.value = "";
    autoResizeChatInput();
    renderChat();
    try {
      const response = await call("send_message", state.chatSessionId, text);
      if (!response?.ok) throw new Error(response?.error || "发送失败");
      if (response.session) {
        state.chatSession = response.session;
        replaceSession(response.session);
      }
      if (response.projects) state.projects = response.projects;
      if (response.run) state.run = response.run;
      state.chatSending = false;
      renderProjects();
      renderSessions();
      renderChat();
      if (response.started || response.session?.status === "running") {
        state.chatAutoSaveDone = false;
        startChatPolling();
      }
    } catch (error) {
      state.chatSending = false;
      await refreshChatSession();
      toast(errorText(error), "error", "发送失败");
    }
  }

  async function refreshChatSession() {
    if (!state.chatSessionId) return null;
    try {
      const response = await call("get_session_chat", state.chatSessionId);
      if (response?.ok && response.session) {
        state.chatSession = response.session;
        replaceSession(response.session);
        if (response.run) state.run = response.run;
        renderChat();
        return response;
      }
    } catch (error) {
      // Keep the existing transcript; the next poll can recover.
    }
    return null;
  }

  function startChatPolling() {
    if (state.chatPolling) return;
    const sessionId = state.chatSessionId;
    if (!sessionId) return;
    state.chatPolling = true;
    const tick = async () => {
      if (!state.chatPolling || state.chatSessionId !== sessionId) return;
      try {
        const response = await call("get_session_chat", sessionId);
        if (response?.ok && response.session) {
          state.chatSession = response.session;
          replaceSession(response.session);
          if (response.run) state.run = response.run;
          renderProjects();
          renderSessions();
          renderChat();
          const running = response.session.status === "running" || Boolean(response.run?.running);
          if (running) {
            setTimeout(tick, 1200);
            return;
          }
          state.chatPolling = false;
          onChatSettled(response);
          return;
        }
      } catch (error) {
        // Retry once more; network/local model hiccups should not kill the UI.
      }
      setTimeout(tick, 1500);
    };
    tick();
  }

  function onChatSettled(response) {
    const session = response.session;
    if (!session) return;
    if (session.status === "completed") {
      toast("手册编写完成，交付包已生成", "success", "任务完成");
      if (session.output_zip && !state.chatAutoSaveDone) {
        state.chatAutoSaveDone = true;
        setTimeout(() => saveDelivery(true, session.output_zip), 750);
      }
    } else if (session.status === "failed") {
      toast(session.error || "请查看运行日志", "error", "任务失败");
    }
  }

  /* ------------------------------------------------------------------ run */
  function prepareRunPage(sessionName) {
    state.lastLogKey = "";
    state.runSessionName = sessionName || "";
    $("#run-title").textContent = sessionName ? `任务运行中 · ${sessionName}` : "任务运行中";
    $("#run-subtitle").textContent = "后台执行，不影响你使用其他应用";
    $("#run-status").textContent = "准备启动…";
    $("#run-time").textContent = "";
    $("#run-zip-path").textContent = "";
    $("#run-log").innerHTML = '<div class="log-placeholder">等待任务日志…</div>';
    const progress = $("#run-progress");
    progress.className = "progress-bar indeterminate";
    progress.style.width = "";
    const badge = $("#run-badge");
    badge.className = "run-badge";
    $("#run-badge-text").textContent = "准备中";
    $("#run-pulse").className = "pulse";
    $("#console-live").className = "console-live";
    $("#console-live").textContent = "LIVE";
    $("#open-run-btn").disabled = true;
    $("#save-zip-btn").disabled = true;
    state.runStartedAt = Date.now();
  }

  function renderLogs(logs) {
    const logNode = $("#run-log");
    if (!logNode) return;
    const key = `${logs.length}:${logs.join("").length}`;
    if (key === state.lastLogKey) return;
    const atBottom = logNode.scrollHeight - logNode.scrollTop - logNode.clientHeight < 50;
    state.lastLogKey = key;
    if (!logs.length) {
      logNode.innerHTML = '<div class="log-placeholder">等待任务日志…</div>';
      return;
    }
    logNode.innerHTML = logs.map((line) => {
      let cls = "log-line";
      if (/失败|error|exception|traceback/i.test(line)) cls += " err";
      else if (/完成|success|passed|已生成|已保存/i.test(line)) cls += " ok";
      else if (/^\[|stage|planning|writing|extraction/i.test(line)) cls += " accent";
      const match = line.match(/^(\d{2}:\d{2}:\d{2})\s+(.*)$/);
      if (match) {
        return `<div class="${cls}"><span class="log-time">${esc(match[1])}</span>  ${esc(match[2])}</div>`;
      }
      return `<div class="${cls}">${esc(line)}</div>`;
    }).join("");
    if (atBottom) logNode.scrollTop = logNode.scrollHeight;
  }

  function renderRunSnapshot(snapshot) {
    if (!snapshot) return;
    state.run = snapshot;
    const running = Boolean(snapshot.running);
    const status = snapshot.status || (running ? "running" : "completed");
    const failed = isFailedStatus(status);
    const success = isSuccessStatus(status);

    const title = $("#run-title");
    if (title) {
      const suffix = state.runSessionName ? ` · ${state.runSessionName}` : "";
      title.textContent = running ? `任务运行中${suffix}` : failed ? "任务失败" : "任务完成";
    }
    const subtitle = $("#run-subtitle");
    if (subtitle) {
      subtitle.textContent = running
        ? snapshot.stage || "后台执行，不影响你使用其他应用"
        : failed
          ? snapshot.error || "请查看下方日志"
          : "交付包已生成";
    }

    const statusNode = $("#run-status");
    if (statusNode) {
      statusNode.textContent = running
        ? snapshot.stage || "运行中…"
        : failed
          ? `任务失败${snapshot.error ? `：${snapshot.error}` : ""}`
          : "任务完成";
    }

    const pulse = $("#run-pulse");
    if (pulse) pulse.className = `pulse ${running ? "" : failed ? "failed" : "done"}`;
    const badge = $("#run-badge");
    const badgeText = $("#run-badge-text");
    if (badge && badgeText) {
      badge.className = `run-badge ${running ? "" : failed ? "failed" : "done"}`;
      badgeText.textContent = running ? "运行中" : failed ? "失败" : "已完成";
    }

    const progress = $("#run-progress");
    if (progress) {
      progress.className = `progress-bar ${running ? "indeterminate" : success ? "done" : ""}`;
      progress.style.width = !running && failed ? "0" : "";
    }

    const live = $("#console-live");
    if (live) {
      live.className = `console-live ${running ? "" : "off"}`;
      live.textContent = running ? "LIVE" : "CLOSED";
    }

    renderLogs(snapshot.logs || []);

    const started = snapshot.started_at ? new Date(snapshot.started_at).getTime() : state.runStartedAt;
    const finished = snapshot.finished_at ? new Date(snapshot.finished_at).getTime() : Date.now();
    const seconds = started ? Math.max(0, Math.round((finished - started) / 1000)) : 0;
    const timeNode = $("#run-time");
    if (timeNode) timeNode.textContent = running ? `已运行 ${formatDuration(seconds)}` : `总耗时 ${formatDuration(seconds)}`;

    const zipPath = snapshot.zip_path || "";
    const zipNode = $("#run-zip-path");
    if (zipNode) {
      zipNode.textContent = zipPath ? `交付包：${zipPath}` : "";
      zipNode.title = zipPath;
    }
    const saveButton = $("#save-zip-btn");
    if (saveButton) saveButton.disabled = !zipPath;
    const openButton = $("#open-run-btn");
    if (openButton) openButton.disabled = !snapshot.run_dir;

    renderHeaderRun();
  }

  function formatDuration(totalSeconds) {
    const minutes = Math.floor(totalSeconds / 60);
    const seconds = totalSeconds % 60;
    return `${String(minutes).padStart(2, "0")}:${String(seconds).padStart(2, "0")}`;
  }

  function renderHeaderRun() {
    const run = state.run;
    const chip = $("#run-chip");
    const navRun = $("#nav-run");
    if (!run || (run.status === "idle" && !run.running && !run.session_id && !run.zip_path)) {
      chip?.classList.add("hidden");
      if (navRun) navRun.hidden = true;
      return;
    }
    if (navRun) navRun.hidden = false;
    if (!chip) return;
    chip.classList.remove("hidden");
    const label = $("#run-chip-text");
    chip.style.cssText = "";
    if (run.running) {
      chip.className = "run-chip";
      if (label) label.textContent = "任务运行中";
    } else if (isFailedStatus(run.status)) {
      chip.className = "run-chip failed";
      if (label) label.textContent = "任务失败 · 查看";
    } else {
      chip.className = "run-chip done";
      if (label) label.textContent = "已完成 · 查看结果";
    }
  }

  function startPolling() {
    if (state.polling) return;
    state.polling = true;
    pollLoop();
  }

  async function pollLoop() {
    if (!state.polling) return;
    try {
      const snapshot = await call("get_run_snapshot");
      renderRunSnapshot(snapshot);
      if (snapshot.running) {
        setTimeout(pollLoop, 700);
      } else {
        state.polling = false;
        await onRunSettled(snapshot);
      }
    } catch (error) {
      setTimeout(pollLoop, 1400);
    }
  }

  async function onRunSettled(snapshot) {
    const failed = isFailedStatus(snapshot.status);
    const success = isSuccessStatus(snapshot.status);
    if (failed) {
      toast(snapshot.error || "请查看运行日志", "error", "任务失败");
    } else if (success) {
      toast("任务完成，交付包已生成", "success", "运行结束");
    }
    await refreshData(true);
    if (success && snapshot.zip_path && !state.autoSaveDone) {
      state.autoSaveDone = true;
      setTimeout(() => saveDelivery(true), 750);
    }
  }

  async function saveDelivery(auto = false, zipPath = "") {
    try {
      const response = await call("save_delivery", zipPath);
      if (response?.ok) {
        toast(`已保存到 ${response.path}`, "success", "交付包已保存");
      } else if (response?.cancelled) {
        toast("已取消保存，交付包仍保留在运行目录", "info", "保留交付包");
      } else {
        throw new Error(response?.error || "保存失败");
      }
    } catch (error) {
      toast(errorText(error), "error", auto ? "自动保存失败" : "保存失败");
    }
  }

  /* ------------------------------------------------------------------ refresh */
  async function refreshData(silent = false) {
    try {
      const data = await call("get_initial_state");
      state.sessions = data.sessions || [];
      state.projects = data.projects || state.projects;
      state.ai = data.ai || state.ai;
      state.config = data.config || state.config;
      if (data.run && (data.run.running || data.run.status !== "idle" || data.run.zip_path || data.run.session_id)) {
        state.run = data.run;
      }
      state.home = data.home || state.home;
      if (!state.projects.some((project) => project.name === state.selectedProject)) {
        state.selectedProject = state.projects[0]?.name || "";
      }
      if (state.chatSessionId) {
        const current = sessionById(state.chatSessionId);
        if (current) state.chatSession = current;
      }
      renderProjects();
      renderSessions();
      renderAi();
      renderHeaderRun();
      if (state.page === "chat") {
        renderChat();
        if (state.chatSession?.status === "running") startChatPolling();
      }
      if (state.page === "run" && state.run) renderRunSnapshot(state.run);
      if (!silent) toast("工作台已刷新", "success");
    } catch (error) {
      if (!silent) toast(errorText(error), "error", "刷新失败");
    }
  }

  /* ------------------------------------------------------------------ modal / toast */
  function showConfirm({
    title = "提示",
    message = "",
    confirmText = "确定",
    cancelText = "取消",
    tone = "warn",
    hideCancel = false,
  } = {}) {
    return new Promise((resolve) => {
      if (state.modalResolver) state.modalResolver(false);
      state.modalResolver = resolve;
      state.modalMode = "confirm";
      $("#modal-title").textContent = title;
      $("#modal-message").textContent = message;
      $("#modal-input-wrap")?.classList.add("hidden");
      const confirm = $("#modal-confirm");
      confirm.textContent = confirmText;
      confirm.className = tone === "danger" ? "btn btn-danger" : "btn btn-primary";
      const cancel = $("#modal-cancel");
      cancel.textContent = cancelText;
      cancel.classList.toggle("hidden", hideCancel);
      const iconNode = $("#modal-icon");
      iconNode.className = `modal-icon ${tone === "danger" ? "danger" : tone === "success" ? "success" : ""}`;
      iconNode.innerHTML = icon(tone === "danger" ? "trash" : tone === "success" ? "check" : "alert");
      $("#modal").classList.remove("hidden");
      setTimeout(() => confirm.focus(), 40);
    });
  }

  function showPrompt({
    title = "输入名称",
    message = "",
    value = "",
    placeholder = "",
    confirmText = "保存",
    cancelText = "取消",
    tone = "warn",
  } = {}) {
    return new Promise((resolve) => {
      if (state.modalResolver) state.modalResolver(false);
      state.modalResolver = resolve;
      state.modalMode = "prompt";
      $("#modal-title").textContent = title;
      $("#modal-message").textContent = message;
      const wrap = $("#modal-input-wrap");
      wrap?.classList.remove("hidden");
      const input = $("#modal-input");
      if (input) {
        input.value = value;
        input.placeholder = placeholder;
      }
      const confirm = $("#modal-confirm");
      confirm.textContent = confirmText;
      confirm.className = "btn btn-primary";
      const cancel = $("#modal-cancel");
      cancel.textContent = cancelText;
      cancel.classList.remove("hidden");
      const iconNode = $("#modal-icon");
      iconNode.className = "modal-icon";
      iconNode.innerHTML = icon("edit");
      $("#modal").classList.remove("hidden");
      setTimeout(() => {
        input?.focus();
        input?.select();
      }, 40);
    });
  }

  function closeModal(confirmed) {
    let result = Boolean(confirmed);
    if (state.modalMode === "prompt" && confirmed) {
      const input = $("#modal-input");
      result = (input?.value || "").trim();
      if (!result) {
        toast("名称不能为空", "warn");
        input?.focus();
        return;
      }
    }
    $("#modal").classList.add("hidden");
    if (state.modalResolver) {
      const resolve = state.modalResolver;
      state.modalResolver = null;
      resolve(result);
    }
  }

  function toast(message, type = "info", title = "") {
    const stack = $("#toast-stack");
    if (!stack) return;
    const titles = { success: "成功", error: "失败", warn: "提醒", info: "提示" };
    const icons = { success: "check", error: "x", warn: "alert", info: "spark" };
    const node = document.createElement("div");
    node.className = `toast ${type}`;
    node.innerHTML = `
      <span class="toast-icon">${icon(icons[type] || "spark")}</span>
      <span class="toast-body">
        <strong>${esc(title || titles[type] || "提示")}</strong>
        <span>${esc(message)}</span>
      </span>`;
    stack.appendChild(node);
    setTimeout(() => {
      node.classList.add("out");
      setTimeout(() => node.remove(), 260);
    }, 3800);
  }

  /* ------------------------------------------------------------------ events */
  function bindEvents() {
    $$("[data-page]").forEach((button) => {
      button.addEventListener("click", () => navigate(button.dataset.page));
    });
    $("#run-chip")?.addEventListener("click", () => showPage("run"));
    $("#refresh-btn")?.addEventListener("click", () => refreshData(false));
    $("#new-session-btn")?.addEventListener("click", createChatSession);
    $("#empty-new-session-btn")?.addEventListener("click", createChatSession);
    $("#chat-new-btn")?.addEventListener("click", createChatSession);
    $("#add-project-btn")?.addEventListener("click", addProject);
    $("#empty-add-project-btn")?.addEventListener("click", addProject);
    $("#project-list")?.addEventListener("click", (event) => {
      const edit = event.target.closest("[data-edit-project]");
      if (edit) {
        renameProject(edit.dataset.editProject);
        return;
      }
      const select = event.target.closest("[data-project]");
      if (!select) return;
      setSelectedProject(select.dataset.project || "");
      showPage("sessions");
    });
    $("#task-open-project-btn")?.addEventListener("click", () => {
      const project = currentProject();
      if (project?.path) openPath(project.path);
    });
    $("#chat-send-btn")?.addEventListener("click", sendChat);
    $("#chat-input")?.addEventListener("input", autoResizeChatInput);
    $("#chat-input")?.addEventListener("keydown", (event) => {
      if (event.key === "Enter" && !event.shiftKey) {
        event.preventDefault();
        sendChat();
      }
    });
    $$("[data-chat-suggestion]").forEach((button) => {
      button.addEventListener("click", () => {
        const input = $("#chat-input");
        if (!input) return;
        input.value = button.dataset.chatSuggestion || "";
        autoResizeChatInput();
        input.focus();
      });
    });
    $("#chat-back-btn")?.addEventListener("click", () => {
      showPage("sessions");
      refreshData(true);
    });
    $("#chat-advanced-btn")?.addEventListener("click", () => {
      if (state.chatSession) openTask(state.chatSession);
    });
    $("#chat-save-btn")?.addEventListener("click", () => saveDelivery(false, state.chatSession?.output_zip || ""));
    $("#chat-run-detail")?.addEventListener("click", () => {
      showPage("run");
      if (state.run) renderRunSnapshot(state.run);
    });
    $("#session-body")?.addEventListener("click", (event) => {
      const button = event.target.closest("[data-action]");
      if (button) {
        handleSessionAction(button.dataset.action, button.dataset.id);
        return;
      }
      const row = event.target.closest("tr[data-id]");
      if (row) {
        const session = sessionById(row.dataset.id);
        if (session) openChat(session);
      }
    });
    $("#session-body")?.addEventListener("dblclick", (event) => {
      const row = event.target.closest("tr[data-id]");
      if (!row) return;
      const session = sessionById(row.dataset.id);
      if (session) openChat(session);
    });
    $$("[data-pick]").forEach((button) => {
      button.addEventListener("click", () => pickPath(button.dataset.pick));
    });
    ["#task-prd", "#task-source", "#task-url", "#task-program"].forEach((selector) => {
      $(selector)?.addEventListener("input", updateModeLabel);
    });
    $("#save-session-btn")?.addEventListener("click", () => saveTask(true));
    $("#start-task-btn")?.addEventListener("click", startTask);
    $$("#protocol-group button").forEach((button) => {
      button.addEventListener("click", () => {
        setProtocol(button.dataset.protocol);
        state.settingsDirty = true;
      });
    });
    $("#s-provider")?.addEventListener("change", () => {
      updateProviderState();
      state.settingsDirty = true;
    });
    ["#s-model", "#s-base", "#s-label"].forEach((selector) => {
      $(selector)?.addEventListener("input", updateConnectionAside);
    });
    $("#test-ai-btn")?.addEventListener("click", testConnection);
    $("#fetch-models-btn")?.addEventListener("click", fetchModels);
    $("#save-settings-btn")?.addEventListener("click", saveSettings);
    $("#open-config-btn")?.addEventListener("click", () => openPath(state.home));
    $("#save-zip-btn")?.addEventListener("click", () => saveDelivery(false));
    $("#open-run-btn")?.addEventListener("click", () => openPath(state.run?.run_dir || ""));
    $("#back-sessions-btn")?.addEventListener("click", () => {
      showPage("sessions");
      refreshData(true);
    });
    $("#modal-confirm")?.addEventListener("click", () => closeModal(true));
    $("#modal-cancel")?.addEventListener("click", () => closeModal(false));
    $("#modal-input")?.addEventListener("keydown", (event) => {
      if (event.key === "Enter") {
        event.preventDefault();
        closeModal(true);
      }
    });
    $$("[data-modal-close]").forEach((node) => node.addEventListener("click", () => closeModal(false)));
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && !$("#modal")?.classList.contains("hidden")) closeModal(false);
      if ((event.ctrlKey || event.metaKey) && event.key === "Enter" && state.page === "task") {
        event.preventDefault();
        startTask();
      }
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", waitForBridge, { once: true });
  } else {
    waitForBridge();
  }
})();
