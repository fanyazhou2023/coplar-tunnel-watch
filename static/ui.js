'use strict';

const $ = (id) => document.getElementById(id);

let recipients = [];
let currentServer = { host: '127.0.0.1', port: 9300 };
let toastTimer = null;
let dirty = false;

const CONFIG_FIELDS = [
  'serverHost', 'serverPort', 'baseUrl', 'accountEmail', 'accountPass',
  'smtpHost', 'smtpPort', 'smtpSecurity', 'smtpSender', 'smtpAuth',
  'smtpNick', 'subject', 'interval', 'changeOnly',
];

function markDirty() {
  if (dirty) return;
  dirty = true;
  $('saveBar').hidden = false;
}

function clearDirty() {
  dirty = false;
  $('saveBar').hidden = true;
}

async function api(path, options = {}) {
  const resp = await fetch(path, {
    headers: { 'Content-Type': 'application/json' },
    ...options,
  });
  const text = await resp.text();
  let data = {};
  try {
    data = text ? JSON.parse(text) : {};
  } catch (_) {
    data = { detail: text };
  }
  if (!resp.ok) {
    const detail = typeof data.detail === 'string' ? data.detail : `请求失败（${resp.status}）`;
    throw new Error(detail);
  }
  return data;
}

function toast(message, bad = false) {
  const node = $('toast');
  node.textContent = message;
  node.className = 'toast' + (bad ? ' bad' : '');
  node.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => {
    node.hidden = true;
  }, 2800);
}

function fmtInterval(seconds) {
  const s = Number(seconds) || 0;
  if (s < 60) return `${s} 秒`;
  if (s % 60 === 0) return `${s / 60} 分钟`;
  return `${Math.floor(s / 60)} 分 ${s % 60} 秒`;
}

/* ---------- 配置表单 ---------- */
function renderConfig(cfg) {
  $('serverHost').value = cfg.server?.host || '127.0.0.1';
  $('serverPort').value = cfg.server?.port || 9300;
  currentServer = { ...(cfg.server || { host: '127.0.0.1', port: 9300 }) };

  $('baseUrl').value = cfg.coplar.base_url || '';
  $('accountEmail').value = cfg.coplar.email || '';
  $('accountPass').value = '';
  $('accountPass').placeholder = cfg.coplar.has_password
    ? '已保存（留空不修改）'
    : '输入 Coplar 登录密码';

  $('smtpHost').value = cfg.smtp.host || '';
  $('smtpPort').value = cfg.smtp.port || 587;
  $('smtpSecurity').value = cfg.smtp.security || 'starttls';
  $('smtpSender').value = cfg.smtp.sender || '';
  $('smtpAuth').value = '';
  $('smtpAuth').placeholder = cfg.smtp.has_auth_code
    ? '已保存（留空不修改）'
    : '输入 SMTP 授权码';
  $('smtpNick').value = cfg.smtp.nickname || '';

  $('subject').value = cfg.subject || '';
  recipients = Array.isArray(cfg.recipients) ? [...cfg.recipients] : [];
  renderRecipients();

  $('interval').value = cfg.interval_seconds || 120;
  updateIntervalLabel();
  $('changeOnly').checked = !!cfg.send_on_change_only;
}

function updateIntervalLabel() {
  $('intervalLabel').textContent = fmtInterval($('interval').value);
}

function renderRecipients() {
  const list = $('recipientTags');
  list.replaceChildren();
  for (const addr of recipients) {
    const li = document.createElement('li');
    li.className = 'tag-item';
    li.append(document.createTextNode(addr));
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.textContent = '×';
    btn.title = '移除';
    btn.addEventListener('click', () => {
      recipients = recipients.filter((item) => item !== addr);
      renderRecipients();
      markDirty();
    });
    li.append(btn);
    list.append(li);
  }
}

function addRecipient() {
  const input = $('recipientInput');
  const addr = input.value.trim();
  if (!addr) return;
  if (!/^[\w.+-]+@[\w-]+(\.[\w-]+)+$/.test(addr)) {
    toast('邮箱格式不正确', true);
    return;
  }
  if (recipients.includes(addr)) {
    toast('这个邮箱已经在列表里了', true);
    return;
  }
  recipients.push(addr);
  input.value = '';
  renderRecipients();
  markDirty();
}

function collectConfig() {
  return {
    server: {
      host: $('serverHost').value.trim() || '127.0.0.1',
      port: Number($('serverPort').value) || 9300,
    },
    coplar: {
      base_url: $('baseUrl').value.trim(),
      email: $('accountEmail').value.trim(),
      password: $('accountPass').value,
    },
    smtp: {
      host: $('smtpHost').value.trim(),
      port: Number($('smtpPort').value) || 587,
      security: $('smtpSecurity').value,
      sender: $('smtpSender').value.trim(),
      auth_code: $('smtpAuth').value,
      nickname: $('smtpNick').value.trim(),
    },
    recipients,
    subject: $('subject').value.trim() || '轨迹守护 动态域名',
    interval_seconds: Number($('interval').value) || 120,
    send_on_change_only: $('changeOnly').checked,
  };
}

/* ---------- 状态渲染 ---------- */
function renderStatus(s) {
  const pill = $('statePill');
  pill.textContent = s.running ? '运行中' : '已停止';
  pill.className = 'pill ' + (s.running ? 'ok' : '');

  $('startBtn').disabled = s.running;
  $('stopBtn').disabled = !s.running;

  $('fetchedAt').textContent = s.fetched_at || '—';
  $('sentAt').textContent = s.sent_at || '—';
  $('sentTo').textContent = s.sent_to && s.sent_to.length ? s.sent_to.join('、') : '—';
  $('checks').textContent = String(s.checks || 0);

  const errBox = $('lastError');
  if (s.last_error) {
    errBox.textContent = `最近错误：${s.last_error}`;
    errBox.hidden = false;
  } else {
    errBox.hidden = true;
    errBox.textContent = '';
  }

  renderTunnels(s.domains || [], s.fetched_at);
}

function renderTunnels(domains, fetchedAt) {
  const list = $('tunnelList');
  list.replaceChildren();
  $('noTunnel').hidden = domains.length > 0;
  $('tunnelMeta').textContent = domains.length ? `${domains.length} 个地址` : '';

  for (const item of domains) {
    const li = document.createElement('li');
    li.className = 'tunnel';

    const link = document.createElement('a');
    link.className = 'url';
    link.href = item.url;
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
    link.textContent = item.url;

    const label = document.createElement('span');
    label.className = 'tag';
    label.textContent = item.name || item.local || '隧道';

    const copy = document.createElement('button');
    copy.type = 'button';
    copy.className = 'copy-btn';
    copy.textContent = '复制';
    copy.addEventListener('click', async () => {
      try {
        await navigator.clipboard.writeText(item.url);
        toast('已复制地址');
      } catch (_) {
        toast('复制失败，请手动选择复制', true);
      }
    });

    li.append(link, label, copy);
    list.append(li);
  }
}

function renderLogs(logs) {
  const list = $('logList');
  const nearBottom = list.scrollHeight - list.scrollTop - list.clientHeight < 40;
  list.replaceChildren();
  for (const entry of logs) {
    const li = document.createElement('li');
    const ts = document.createElement('span');
    ts.className = 'log-ts';
    ts.textContent = entry.ts ? entry.ts.slice(11) : '';
    const msg = document.createElement('span');
    msg.className = entry.level || 'info';
    msg.textContent = entry.message;
    li.append(ts, msg);
    list.append(li);
  }
  if (nearBottom) list.scrollTop = list.scrollHeight;
}

/* ---------- 数据加载 ---------- */
async function refreshStatus() {
  try {
    const s = await api('/api/status');
    renderStatus(s);
  } catch (err) {
    $('statePill').textContent = '无法连接服务';
    $('statePill').className = 'pill err';
  }
}

async function refreshLogs() {
  try {
    const data = await api('/api/logs?limit=200');
    renderLogs(data.logs || []);
  } catch (_) {
    /* 状态接口已经提示连接问题 */
  }
}

async function saveConfig() {
  const prev = { ...currentServer };
  const [btn1, btn2] = [$('saveBtn'), $('saveBtnSticky')];
  btn1.disabled = true;
  btn2.disabled = true;
  try {
    const r = await api('/api/config', {
      method: 'PUT',
      body: JSON.stringify(collectConfig()),
    });
    renderConfig(r.config);
    clearDirty();
    const serverChanged =
      String(r.config.server?.host) !== String(prev.host) ||
      Number(r.config.server?.port) !== Number(prev.port);
    toast(serverChanged ? '已保存，重启控制台后使用新的监听地址' : '配置已保存');
    refreshStatus();
    refreshLogs();
  } catch (err) {
    toast(err.message, true);
  } finally {
    btn1.disabled = false;
    btn2.disabled = false;
  }
}

/* ---------- 事件 ---------- */
function bind() {
  $('startBtn').addEventListener('click', async () => {
    if (dirty) {
      toast('有未保存的修改，请先点「保存配置」', true);
      return;
    }
    try {
      const r = await api('/api/start', { method: 'POST' });
      toast(r.started ? '服务已启动' : '服务已在运行');
    } catch (err) {
      toast(err.message, true);
    }
    refreshStatus();
  });

  $('stopBtn').addEventListener('click', async () => {
    try {
      const r = await api('/api/stop', { method: 'POST' });
      toast(r.stopped ? '服务已停止' : '服务本来就没在运行');
    } catch (err) {
      toast(err.message, true);
    }
    refreshStatus();
  });

  $('fetchBtn').addEventListener('click', async () => {
    const btn = $('fetchBtn');
    btn.disabled = true;
    btn.textContent = '检查中…';
    try {
      const r = await api('/api/fetch-now', { method: 'POST' });
      toast(r.sent ? `地址有更新，已发送邮件（${r.domains.length} 个）` : '地址未变化，未发送');
    } catch (err) {
      toast(err.message, true);
    } finally {
      btn.disabled = false;
      btn.textContent = '立即检查';
      refreshStatus();
      refreshLogs();
    }
  });

  $('testBtn').addEventListener('click', async () => {
    const btn = $('testBtn');
    btn.disabled = true;
    try {
      const r = await api('/api/test-email', { method: 'POST' });
      toast(`测试邮件已发送：${r.recipients.join('、')}`);
    } catch (err) {
      toast(err.message, true);
    } finally {
      btn.disabled = false;
      refreshStatus();
      refreshLogs();
    }
  });

  $('saveBtn').addEventListener('click', saveConfig);
  $('saveBtnSticky').addEventListener('click', saveConfig);

  for (const id of CONFIG_FIELDS) {
    const el = $(id);
    el.addEventListener('input', markDirty);
    el.addEventListener('change', markDirty);
  }

  window.addEventListener('beforeunload', (event) => {
    if (!dirty) return;
    event.preventDefault();
    event.returnValue = '';
  });

  $('addRecipient').addEventListener('click', addRecipient);
  $('recipientInput').addEventListener('keydown', (event) => {
    if (event.key === 'Enter') {
      event.preventDefault();
      addRecipient();
    }
  });

  $('interval').addEventListener('input', updateIntervalLabel);

  $('clearLogs').addEventListener('click', async () => {
    try {
      await api('/api/logs/clear', { method: 'POST' });
      renderLogs([]);
    } catch (err) {
      toast(err.message, true);
    }
  });
}

/* ---------- 启动 ---------- */
async function init() {
  bind();
  $('currentUrl').textContent = location.origin;
  try {
    const cfg = await api('/api/config');
    renderConfig(cfg);
    clearDirty();
  } catch (err) {
    toast(`读取配置失败：${err.message}`, true);
  }
  await Promise.all([refreshStatus(), refreshLogs()]);
  setInterval(refreshStatus, 3000);
  setInterval(refreshLogs, 3000);
}

init();
