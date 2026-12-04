const state = {
  user: null,
  projects: [],
  users: [],
  tasks: [],
  statusLabels: { todo: '待处理', in_progress: '进行中', done: '已完成' },
};

const $ = (selector) => document.querySelector(selector);
const listEl = $('#task-list');
const toastEl = $('#toast');
const toastText = $('#toast-text');
let toastTimer = null;
let searchTimer = null;

async function api(url, options = {}) {
  const response = await fetch(url, {
    headers: { 'Content-Type': 'application/json' },
    ...options,
  });
  if (response.status === 401) {
    window.location.href = '/';
    throw new Error('未登录');
  }
  const data = await response.json();
  if (!response.ok || !data.ok) {
    throw new Error(data.error || '请求失败');
  }
  return data;
}

function showToast(message) {
  toastText.textContent = message;
  toastEl.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { toastEl.hidden = true; }, 3200);
}

function setStats(stats) {
  $('#stat-todo').textContent = stats.todo ?? 0;
  $('#stat-progress').textContent = stats.in_progress ?? 0;
  $('#stat-done').textContent = stats.done ?? 0;
}

async function loadBootstrap() {
  const data = await api('/api/bootstrap');
  state.user = data.user;
  state.projects = data.projects || [];
  state.users = data.users || [];
  state.statusLabels = { ...state.statusLabels, ...(data.statusLabels || {}) };
  $('[data-testid="user-name"]').textContent = data.user.display_name;
  $('[data-testid="avatar"]').textContent = (data.user.display_name || '验').slice(0, 1);
  setStats(data.stats || {});

  const projectSelect = $('#project-id');
  if (state.projects.length) {
    projectSelect.value = state.projects[0].id;
  }
  const assigneeSelect = $('#assignee-select');
  assigneeSelect.innerHTML = '';
  state.users.forEach((user) => {
    const option = document.createElement('option');
    option.value = user.id;
    option.textContent = `${user.display_name}（${user.username}）`;
    if (user.id === data.user.id) option.selected = true;
    assigneeSelect.appendChild(option);
  });
}

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function renderTasks() {
  listEl.innerHTML = '';
  if (!state.tasks.length) {
    const empty = element('div', 'empty-state', '没有匹配的任务，试试调整搜索词或状态筛选。');
    empty.dataset.testid = 'empty-state';
    listEl.appendChild(empty);
    $('#task-count').textContent = '0 条任务';
    return;
  }
  state.tasks.forEach((task) => {
    const row = element('div', 'task-row');
    row.dataset.testid = 'task-row';
    row.dataset.status = task.status;
    row.dataset.taskId = task.id;

    const accent = element('div', 'task-accent');
    const body = element('div', 'task-body');
    const titleLine = element('div', 'task-title-line');
    const title = element('span', 'task-title', task.title);
    title.dataset.testid = 'task-title-text';
    const priority = element('span', 'priority-dot ' + task.priority);
    titleLine.append(title, priority);

    const desc = element('div', 'task-desc', task.description || '暂无描述');
    const meta = element('div', 'task-meta');
    const project = element('span', '', `项目：${task.project_name}`);
    const assignee = element('span', '', `负责人：${task.assignee_name}`);
    const created = element('span', '', `创建：${(task.created_at || '').slice(0, 16)}`);
    meta.append(project, assignee, created);
    body.append(titleLine, desc, meta);

    const actions = element('div', 'task-actions');
    const badge = element('span', 'status-badge', task.status_label || state.statusLabels[task.status] || task.status);
    badge.dataset.testid = 'status-badge';
    badge.dataset.status = task.status;
    const complete = element('button', 'complete-btn', task.status === 'done' ? '已完成' : '标记完成');
    complete.dataset.testid = 'complete-btn';
    complete.disabled = task.status === 'done';
    complete.addEventListener('click', () => completeTask(task));
    actions.append(badge, complete);

    row.append(accent, body, actions);
    listEl.appendChild(row);
  });
  $('#task-count').textContent = `${state.tasks.length} 条任务`;
}

async function loadTasks() {
  const q = $('#search-input').value.trim();
  const status = $('#status-filter').value;
  const params = new URLSearchParams({ q, status });
  try {
    const data = await api('/api/tasks?' + params.toString());
    state.tasks = data.tasks || [];
    renderTasks();
  } catch (error) {
    listEl.innerHTML = '';
    listEl.appendChild(element('div', 'empty-state', error.message));
  }
}

async function refreshStats() {
  try {
    const data = await api('/api/bootstrap');
    setStats(data.stats || {});
  } catch (error) {
    console.warn(error);
  }
}

async function completeTask(task) {
  try {
    await api(`/api/tasks/${task.id}/complete`, { method: 'POST', body: '{}' });
    showToast(`任务「${task.title}」已完成，状态已回写`);
    await loadTasks();
    await refreshStats();
  } catch (error) {
    showToast(error.message);
  }
}

$('#create-task-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  const title = $('#task-title').value.trim();
  const description = $('#task-description').value.trim();
  const priority = $('#priority-select').value;
  const assignee_id = Number($('#assignee-select').value);
  const project_id = Number($('#project-id').value);
  const errorBox = $('#create-error');
  errorBox.hidden = true;
  if (!title) {
    errorBox.textContent = '请填写任务标题';
    errorBox.hidden = false;
    return;
  }
  const submit = $('[data-testid="create-task-btn"]');
  submit.disabled = true;
  try {
    const data = await api('/api/tasks', {
      method: 'POST',
      body: JSON.stringify({ title, description, priority, assignee_id, project_id }),
    });
    $('#task-title').value = '';
    $('#task-description').value = '';
    showToast(data.message || '任务创建成功');
    await loadTasks();
    await refreshStats();
  } catch (error) {
    errorBox.textContent = error.message;
    errorBox.hidden = false;
  } finally {
    submit.disabled = false;
  }
});

$('#search-input').addEventListener('input', () => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(loadTasks, 220);
});

$('#status-filter').addEventListener('change', loadTasks);

$('#logout-btn').addEventListener('click', async () => {
  try { await api('/api/logout', { method: 'POST', body: '{}' }); } catch (error) { console.warn(error); }
  window.location.href = '/';
});

const formatter = new Intl.DateTimeFormat('zh-CN', { year: 'numeric', month: 'long', day: 'numeric', weekday: 'long' });
$('#today').textContent = formatter.format(new Date());

(async function init() {
  try {
    await loadBootstrap();
    await loadTasks();
  } catch (error) {
    listEl.innerHTML = '';
    listEl.appendChild(element('div', 'empty-state', error.message));
  }
})();
