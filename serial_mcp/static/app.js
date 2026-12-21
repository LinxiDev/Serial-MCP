/* 串口 MCP 控制台前端逻辑：无构建、无外部依赖 */
(() => {
  'use strict';

  const MAX_EVENTS = 2000;
  const RENDER_REBUILD_THRESHOLD = 600;
  const HISTORY_LIMIT = 50;
  const QUICK_LIMIT = 20;
  const WS_CLOSE_UNAUTHORIZED = 4401;

  const KEYS = {
    config: 'serial-mcp:config',
    view: 'serial-mcp:view',
    timestamps: 'serial-mcp:timestamps',
    autoscroll: 'serial-mcp:autoscroll',
    sendFormat: 'serial-mcp:send-format',
    lineEnding: 'serial-mcp:line-ending',
    history: 'serial-mcp:send-history',
    quick: 'serial-mcp:quick',
    quickPresets: 'serial-mcp:quick-presets',
    apiKey: 'serial-mcp:api-key',
    theme: 'serial-mcp:theme',
  };
  const SOURCE_LABELS = {
    web: 'Web',
    'mcp-stdio': 'stdio MCP',
    'mcp-http': 'HTTP MCP',
    rest: 'REST',
    periodic: '周期',
    sequence: '序列',
    terminal: '终端输入',
    mcp: 'MCP',
    api: 'API',
  };
  const QUICK_ENDINGS = ['none', 'lf', 'crlf', 'cr'];
  const SEND_ENDINGS = ['none', 'lf', 'crlf', 'cr'];
  const DEFAULT_CONFIG = {
    port: '',
    baudrate: 115200,
    bytesize: 8,
    parity: 'N',
    stopbits: 1,
    xonxoff: false,
    rtscts: false,
    dsrdtr: false,
  };
  const ENDING_BYTES = { none: 0, lf: 1, crlf: 2, cr: 1 };

  const $ = (id) => document.getElementById(id);

  const state = {
    authRequired: false,
    apiKey: '',
    authRemember: true,
    authModalOpen: false,
    info: null,
    ready: false,
    busy: false,
    busyAction: null,
    sending: false,
    signalBusy: null,

    ports: [],
    portsRefreshing: false,
    status: null,
    config: { ...DEFAULT_CONFIG },
    filesConfig: null,
    files: [],
    fileHttpBases: [],
    fileTftpBases: [],
    fileTftp: null,
    filesUploading: false,
    fileReturnFocus: null,

    events: [],
    lastEventId: 0,
    clearedUpToId: 0,
    pendingCount: 0,
    paused: false,
    viewMode: 'terminal',
    term: null,
    showTimestamp: true,
    autoScroll: true,
    followBottom: true,
    newBelowCount: 0,
    renderQueue: [],
    renderScheduled: false,
    filterCountDirty: false,
    searchQuery: '',
    directionFilter: 'all',

    sendFormat: 'text',
    lineEnding: 'none',
    history: [],
    historyIndex: -1,
    historyDraft: '',

    quickCommands: [],
    quickEditingIndex: -1,
    quickFormFormat: 'text',
    quickFormEscaped: false,

    periodic: {
      running: false,
      sent: 0,
      limit: 0,
      period_ms: 0,
      source: null,
      completed: false,
      cancelled: false,
      last_error: null,
    },
    periodicIndex: -1,
    fileTransfers: new Map(),
    fileFilterBusy: false,
    fileFilterEditing: null,
    fileFilterDraft: '',
    fileFilterLastExtensions: null,
    fileFilterStatusTimer: null,

    mobileConnExpanded: false,
    mobileMedia: null,

    ws: null,
    wsWanted: false,
    wsConnected: false,
    wsReconnectAttempt: 0,
    wsReconnectTimer: null,
    hadWsDrop: false,
    hadSnapshot: false,

    mcpUrl: '',
    mcpUrls: [],
    mcpMode: 'http',
    guideTab: 'mcp',
    theme: 'auto',
    themeMedia: null,
    liveFormSignature: '',

    statusRefreshTimer: null,
    searchDebounceTimer: null,
    toastTimers: new WeakMap(),
    lastFocus: null,
    copyReturnFocus: null,
  };

  let portCombobox = null;
  let baudCombobox = null;
  let terminalInputTimer = null;
  let terminalInputSending = false;
  let terminalInputUrgent = false;
  let terminalInputBuffer = [];
  let terminalComposing = false;
  const terminalTextEncoder = new TextEncoder();
  const TERMINAL_INPUT_BATCH_MS = 12;
  const TERMINAL_INPUT_CHUNK_BYTES = 2048;
  const TERMINAL_KEY_SEQUENCES = {
    Enter: '\r',
    Backspace: '\x7f',
    Tab: '\t',
    Escape: '\x1b',
    ArrowUp: '\x1b[A',
    ArrowDown: '\x1b[B',
    ArrowRight: '\x1b[C',
    ArrowLeft: '\x1b[D',
    Home: '\x1b[H',
    End: '\x1b[F',
    Insert: '\x1b[2~',
    Delete: '\x1b[3~',
    PageUp: '\x1b[5~',
    PageDown: '\x1b[6~',
    F1: '\x1bOP',
    F2: '\x1bOQ',
    F3: '\x1bOR',
    F4: '\x1bOS',
    F5: '\x1b[15~',
    F6: '\x1b[17~',
    F7: '\x1b[18~',
    F8: '\x1b[19~',
    F9: '\x1b[20~',
    F10: '\x1b[21~',
    F11: '\x1b[23~',
    F12: '\x1b[24~',
  };

  class ApiError extends Error {
    constructor(message, status, payload) {
      super(message);
      this.name = 'ApiError';
      this.status = status;
      this.payload = payload;
    }
  }

  // ---------------------------------------------------------------------
  // 基础工具
  // ---------------------------------------------------------------------

  function safeGet(storage, key) {
    try {
      return storage.getItem(key);
    } catch (_) {
      return null;
    }
  }

  function safeSet(storage, key, value) {
    try {
      storage.setItem(key, value);
    } catch (_) {
      /* 隐私模式或存储已满时忽略 */
    }
  }

  function safeRemove(storage, key) {
    try {
      storage.removeItem(key);
    } catch (_) {
      /* ignore */
    }
  }

  function readJSON(key, fallback) {
    const raw = safeGet(localStorage, key);
    if (raw === null) return fallback;
    try {
      return JSON.parse(raw);
    } catch (_) {
      return fallback;
    }
  }

  function pad(value, length = 2) {
    return String(value).padStart(length, '0');
  }

  function formatTime(ts) {
    const d = new Date(Number(ts) * 1000);
    if (Number.isNaN(d.getTime())) return '--:--:--.---';
    return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}.${pad(d.getMilliseconds(), 3)}`;
  }

  function formatDateTime(ts) {
    const d = new Date(Number(ts) * 1000);
    if (Number.isNaN(d.getTime())) return '';
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}.${pad(d.getMilliseconds(), 3)}`;
  }

  function formatFileStamp() {
    const d = new Date();
    return `${d.getFullYear()}${pad(d.getMonth() + 1)}${pad(d.getDate())}-${pad(d.getHours())}${pad(d.getMinutes())}${pad(d.getSeconds())}`;
  }

  function formatBytes(n) {
    const value = Number(n) || 0;
    if (value < 1024) return `${value} B`;
    if (value < 1024 * 1024) return `${(value / 1024).toFixed(value < 10240 ? 2 : 1)} KB`;
    if (value < 1024 * 1024 * 1024) return `${(value / 1024 / 1024).toFixed(2)} MB`;
    return `${(value / 1024 / 1024 / 1024).toFixed(2)} GB`;
  }

  function formatConfig(cfg) {
    if (!cfg) return '';
    return `${cfg.baudrate} ${cfg.bytesize}${cfg.parity}${cfg.stopbits}`;
  }

  function displayText(text) {
    if (typeof text !== 'string') return '';
    return text
      .replace(/\r\n/g, '\n')
      .replace(/\r/g, '\n')
      .replace(/\x00/g, '␀')
      .replace(/[\x01-\x08\x0B\x0C\x0E-\x1F\x7F]/g, '·');
  }

  function parseHexInput(text) {
    const cleaned = String(text).replace(/0x|\\x/gi, '').replace(/[\s,;:_-]+/g, '');
    if (!cleaned) return { ok: true, bytes: 0, error: '' };
    if (!/^[0-9a-fA-F]+$/.test(cleaned)) return { ok: false, bytes: 0, error: 'HEX 数据包含非法字符' };
    if (cleaned.length % 2 !== 0) return { ok: false, bytes: 0, error: 'HEX 数据长度需为偶数' };
    return { ok: true, bytes: cleaned.length / 2, error: '' };
  }

  // ---------------------------------------------------------------------
  // Toast 与复制
  // ---------------------------------------------------------------------

  function dismissToast(toast) {
    const timer = state.toastTimers.get(toast);
    if (timer) {
      clearTimeout(timer);
      state.toastTimers.delete(toast);
    }
    toast.classList.remove('show');
    setTimeout(() => toast.remove(), 220);
  }

  function showToast(message, type = 'info', duration = 3600) {
    const container = $('toastContainer');
    if (!container) return;
    const toast = document.createElement('div');
    toast.className = `toast toast-${type}`;
    toast.textContent = message;
    toast.title = '点击关闭';
    toast.addEventListener('click', () => dismissToast(toast));
    container.appendChild(toast);
    while (container.children.length > 4) container.firstElementChild.remove();
    requestAnimationFrame(() => toast.classList.add('show'));
    const timer = setTimeout(() => dismissToast(toast), duration);
    state.toastTimers.set(toast, timer);
  }

  async function copyText(text) {
    if (navigator.clipboard && window.isSecureContext) {
      try {
        await navigator.clipboard.writeText(text);
        return true;
      } catch (_) {
        /* 回退到 execCommand */
      }
    }
    const helper = document.createElement('textarea');
    helper.value = text;
    helper.setAttribute('readonly', '');
    helper.style.cssText = 'position:fixed;left:-9999px;top:0;opacity:0;';
    document.body.appendChild(helper);
    helper.select();
    let ok = false;
    try {
      ok = document.execCommand('copy');
    } catch (_) {
      ok = false;
    }
    helper.remove();
    return ok;
  }

  function showCopyFallback(text) {
    state.copyReturnFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const textarea = $('copyFallbackText');
    textarea.value = text;
    $('copyModal').hidden = false;
    syncPageInert();
    setTimeout(() => {
      textarea.focus();
      textarea.select();
      try {
        textarea.setSelectionRange(0, textarea.value.length);
      } catch (_) {
        /* ignore */
      }
    }, 30);
  }

  function closeCopyModal() {
    if ($('copyModal').hidden) return;
    $('copyModal').hidden = true;
    syncPageInert();
    const back = state.copyReturnFocus;
    state.copyReturnFocus = null;
    if (back && document.contains(back) && !back.closest('[inert]')) {
      try {
        back.focus();
      } catch (_) {
        /* ignore */
      }
    }
  }

  async function handleCopyClick(event) {
    const button = event.target.closest('[data-copy-target]');
    if (!button) return;
    const target = $(button.dataset.copyTarget);
    if (!target) return;
    const text = target.textContent || '';
    if (!text.trim()) {
      showToast('暂无可复制内容', 'info');
      return;
    }
    const ok = await copyText(text);
    if (ok) {
      button.classList.add('copied');
      showToast(`${button.dataset.copyLabel || '内容'}已复制`, 'success', 2200);
      setTimeout(() => button.classList.remove('copied'), 1200);
    } else {
      showCopyFallback(text);
    }
  }

  // ---------------------------------------------------------------------
  // 偏好与配置
  // ---------------------------------------------------------------------

  function loadConfig() {
    const saved = readJSON(KEYS.config, {});
    const source = saved && typeof saved === 'object' ? saved : {};
    const cfg = { ...DEFAULT_CONFIG, ...source };
    cfg.port = typeof cfg.port === 'string' ? cfg.port : '';
    const baud = Number(cfg.baudrate);
    cfg.baudrate = Number.isInteger(baud) && baud >= 1 && baud <= 12000000 ? baud : DEFAULT_CONFIG.baudrate;
    const bytesize = Number(cfg.bytesize);
    cfg.bytesize = [5, 6, 7, 8].includes(bytesize) ? bytesize : 8;
    cfg.parity = ['N', 'E', 'O', 'M', 'S'].includes(cfg.parity) ? cfg.parity : 'N';
    const stopbits = Number(cfg.stopbits);
    cfg.stopbits = [1, 1.5, 2].includes(stopbits) ? stopbits : 1;
    cfg.xonxoff = Boolean(cfg.xonxoff);
    cfg.rtscts = Boolean(cfg.rtscts);
    cfg.dsrdtr = Boolean(cfg.dsrdtr);
    return cfg;
  }

  // TPLink 中断周期指令：tpl+CR、slp+CR、tpl+CR、Ctrl+C+CR，每 55ms 一组，共 24 组
  // 默认以文本（转义显示）保存，实际发送字节与 HEX 74 70 6C 0D 73 6C 70 0D 74 70 6C 0D 03 0D 完全一致
  const TPLINK_INTERRUPT_PRESET = {
    label: 'TPLink中断',
    text: 'tpl\\rslp\\rtpl\\r\\x03\\r',
    format: 'text',
    escaped: true,
    lineEnding: 'none',
    count: 24,
    intervalMs: 55,
  };
  const TPLINK_LEGACY_HEX_TEXT = '74 70 6C 0D 73 6C 70 0D 74 70 6C 0D 03 0D';
  const QUICK_PRESETS_VERSION = '4';

  function normalizeQuickCommand(item) {
    if (typeof item === 'string') {
      const text = item.trim();
      return text ? { text, format: 'text', lineEnding: 'none', count: 0, intervalMs: 1000 } : null;
    }
    if (!item || typeof item !== 'object') return null;
    const text = String(item.text || '').trim();
    if (!text) return null;
    const rawCount = Number(item.count);
    const count = Number.isInteger(rawCount) && rawCount >= 0 && rawCount <= 1000000 ? rawCount : 0;
    const rawInterval = Number(item.intervalMs);
    const intervalMs = rawInterval === 0
      ? 0
      : (Number.isInteger(rawInterval) && rawInterval >= 1 && rawInterval <= 3600000
        ? rawInterval
        : 1000);
    const command = {
      text,
      format: item.format === 'hex' ? 'hex' : 'text',
      // 兼容旧版「跟随当前」配置：快捷指令结尾符号已与高级发送解耦，统一回退为不追加
      lineEnding: item.lineEnding === 'inherit'
        ? 'none'
        : (QUICK_ENDINGS.includes(item.lineEnding) ? item.lineEnding : 'none'),
      count: intervalMs === 0 ? 0 : count,
      intervalMs,
    };
    if (typeof item.label === 'string' && item.label.trim()) {
      command.label = item.label.trim().slice(0, 40);
    }
    if (item.escaped === true && command.format === 'text') {
      command.escaped = true;
    }
    return command;
  }

  function quickCommandKey(command) {
    return `${command.format}|${command.lineEnding}|${command.text}`;
  }

  function loadQuickCommands() {
    const raw = readJSON(KEYS.quick, []);
    if (!Array.isArray(raw)) return [];
    const list = [];
    const seen = new Set();
    for (const item of raw) {
      const command = normalizeQuickCommand(item);
      if (!command) continue;
      const key = quickCommandKey(command);
      if (seen.has(key)) continue;
      seen.add(key);
      list.push(command);
      if (list.length >= QUICK_LIMIT) break;
    }
    return list;
  }

  function saveQuickCommands() {
    safeSet(localStorage, KEYS.quick, JSON.stringify(state.quickCommands));
  }

  function quickHexFingerprint(text) {
    return String(text || '').replace(/0x|\\x/gi, '').replace(/[\s,;:_-]+/g, '').toLowerCase();
  }

  function isLegacyTplinkPreset(command) {
    return Boolean(
      command
      && command.label === TPLINK_INTERRUPT_PRESET.label
      && command.format === 'hex'
      && !command.escaped
      && quickHexFingerprint(command.text) === quickHexFingerprint(TPLINK_LEGACY_HEX_TEXT),
    );
  }

  function ensureBuiltInQuickPresets() {
    const savedVersion = safeGet(localStorage, KEYS.quickPresets);
    if (savedVersion === QUICK_PRESETS_VERSION) return;
    // 旧版内置预设默认为 HEX，升级为默认文本（转义显示）；保留用户自定义的次数 / 周期 / 结尾
    for (const command of state.quickCommands) {
      if (!isLegacyTplinkPreset(command)) continue;
      command.format = 'text';
      command.text = TPLINK_INTERRUPT_PRESET.text;
      command.escaped = true;
      if (command.intervalMs === 0) command.count = 0;
    }
    if (savedVersion === null) {
      const preset = normalizeQuickCommand(TPLINK_INTERRUPT_PRESET);
      if (preset) {
        const key = quickCommandKey(preset);
        const exists = state.quickCommands.some((item) => quickCommandKey(item) === key);
        if (!exists) {
          state.quickCommands.unshift(preset);
          if (state.quickCommands.length > QUICK_LIMIT) {
            state.quickCommands = state.quickCommands.slice(0, QUICK_LIMIT);
          }
        }
      }
    }
    safeSet(localStorage, KEYS.quickPresets, QUICK_PRESETS_VERSION);
    saveQuickCommands();
  }

  function loadSendHistory() {
    const raw = readJSON(KEYS.history, []);
    if (!Array.isArray(raw)) return [];
    return raw.filter((item) => typeof item === 'string' && item.length > 0).slice(-HISTORY_LIMIT);
  }

  function saveSendHistory() {
    safeSet(localStorage, KEYS.history, JSON.stringify(state.history.slice(-HISTORY_LIMIT)));
  }

  function loadPreferences() {
    state.config = loadConfig();
    const savedView = safeGet(localStorage, KEYS.view);
    // 兼容旧版：旧值 text 迁移为默认的连续终端视图；日志视图使用 log
    state.viewMode = savedView === 'hex' ? 'hex' : (savedView === 'log' ? 'log' : 'terminal');
    state.term = createTerminalModel();
    const ts = safeGet(localStorage, KEYS.timestamps);
    state.showTimestamp = ts === null ? true : ts === '1';
    const as = safeGet(localStorage, KEYS.autoscroll);
    state.autoScroll = as === null ? true : as === '1';
    state.followBottom = true;
    const sf = safeGet(localStorage, KEYS.sendFormat);
    state.sendFormat = sf === 'hex' ? 'hex' : 'text';
    const le = safeGet(localStorage, KEYS.lineEnding);
    state.lineEnding = SEND_ENDINGS.includes(le) ? le : 'none';
    state.history = loadSendHistory();
    state.quickCommands = loadQuickCommands();
    ensureBuiltInQuickPresets();
    const localKey = safeGet(localStorage, KEYS.apiKey) || '';
    const sessionKey = safeGet(sessionStorage, KEYS.apiKey) || '';
    state.apiKey = sessionKey || localKey;
    state.authRemember = localKey !== '' || sessionKey === '';
    const savedTheme = safeGet(localStorage, KEYS.theme);
    state.theme = savedTheme === 'light' || savedTheme === 'dark' ? savedTheme : 'auto';
  }

  // ---------------------------------------------------------------------
  // 外观主题：跟随系统 / 亮色 / 暗色
  // ---------------------------------------------------------------------

  function systemTheme() {
    return state.themeMedia && state.themeMedia.matches ? 'light' : 'dark';
  }

  function resolveTheme() {
    return state.theme === 'auto' ? systemTheme() : state.theme;
  }

  function applyTheme() {
    const effective = resolveTheme();
    document.documentElement.setAttribute('data-theme', effective);
    const button = $('themeBtn');
    if (!button) return;
    const icon = state.theme === 'auto' ? '#i-auto' : (state.theme === 'light' ? '#i-sun' : '#i-moon');
    $('themeIconUse').setAttribute('href', icon);
    const label = state.theme === 'auto'
      ? `跟随系统（当前 2026 ${effective === 'light' ? '浅色' : '深色'}）`
      : `VS Code 2026 ${state.theme === 'light' ? '浅色' : '深色'}`;
    button.title = `外观：${label}，点击切换`;
    button.setAttribute('aria-label', `切换外观主题，当前${label}`);
  }

  function applyThemePreference(theme, options = {}) {
    state.theme = ['light', 'dark'].includes(theme) ? theme : 'auto';
    if (state.theme === 'auto') safeRemove(localStorage, KEYS.theme);
    else safeSet(localStorage, KEYS.theme, state.theme);
    applyTheme();
    if (options.announce) {
      const effective = resolveTheme();
      const text = state.theme === 'auto'
        ? `外观：跟随系统（2026 ${effective === 'light' ? '浅色' : '深色'}）`
        : `外观：VS Code 2026 ${state.theme === 'light' ? '浅色' : '深色'}`;
      showToast(text, 'info', 1800);
    }
  }

  function cycleTheme() {
    const order = ['auto', 'light', 'dark'];
    const next = order[(order.indexOf(state.theme) + 1) % order.length];
    applyThemePreference(next, { announce: true });
  }

  function setupTheme() {
    state.themeMedia = window.matchMedia ? window.matchMedia('(prefers-color-scheme: light)') : null;
    applyTheme();
    if (state.themeMedia) {
      const onSystemThemeChange = () => {
        if (state.theme === 'auto') applyTheme();
      };
      if (typeof state.themeMedia.addEventListener === 'function') {
        state.themeMedia.addEventListener('change', onSystemThemeChange);
      } else if (typeof state.themeMedia.addListener === 'function') {
        state.themeMedia.addListener(onSystemThemeChange);
      }
    }
  }

  function storeApiKey(key, remember) {
    safeRemove(localStorage, KEYS.apiKey);
    safeRemove(sessionStorage, KEYS.apiKey);
    const storage = remember ? localStorage : sessionStorage;
    safeSet(storage, KEYS.apiKey, key);
  }

  function clearStoredApiKey() {
    safeRemove(localStorage, KEYS.apiKey);
    safeRemove(sessionStorage, KEYS.apiKey);
  }

  function applyConfigToForm() {
    const cfg = state.config;
    renderPortOptions(cfg.port);
    $('baudrateInput').value = String(cfg.baudrate);
    $('bytesizeSelect').value = String(cfg.bytesize);
    $('paritySelect').value = cfg.parity;
    $('stopbitsSelect').value = String(cfg.stopbits);
    $('rtsctsInput').checked = cfg.rtscts;
    $('xonxoffInput').checked = cfg.xonxoff;
    $('dsrdtrInput').checked = cfg.dsrdtr;
    if (baudCombobox) {
      baudCombobox.close();
      baudCombobox.sync();
    }
    updateFlowSummary();
    updatePortMeta();
  }

  function readFormConfig() {
    const port = getSelectedPort();
    const baudText = $('baudrateInput').value.trim();
    const baudrate = Number(baudText);
    if (!/^\d+$/.test(baudText) || !Number.isInteger(baudrate) || baudrate < 1 || baudrate > 12000000) {
      throw new Error('波特率必须是 1 ~ 12000000 之间的整数');
    }
    return {
      port,
      baudrate,
      bytesize: Number($('bytesizeSelect').value),
      parity: $('paritySelect').value,
      stopbits: Number($('stopbitsSelect').value),
      xonxoff: $('xonxoffInput').checked,
      rtscts: $('rtsctsInput').checked,
      dsrdtr: $('dsrdtrInput').checked,
    };
  }

  // 下拉选择组合框（端口仅可选择，波特率支持下拉 + 手动输入）
  function setupCombobox({ rootId, inputId, toggleId, menuId, listId, optionSelector, valueAttr, onChange, onOpen, selectOnly = false }) {
    const root = $(rootId);
    const input = $(inputId);
    const toggle = $(toggleId);
    const menu = $(menuId);
    const list = $(listId);
    let activeIndex = -1;

    function getOptions() {
      return Array.from(list.querySelectorAll(optionSelector));
    }

    function isOpen() {
      return !menu.hidden;
    }

    function updateActive(scrollIntoView = false) {
      const options = getOptions();
      let activeOption = null;
      options.forEach((option, index) => {
        const active = index === activeIndex;
        option.classList.toggle('is-active', active);
        if (active) activeOption = option;
      });
      if (activeOption) input.setAttribute('aria-activedescendant', activeOption.id);
      else input.removeAttribute('aria-activedescendant');
      if (activeOption && scrollIntoView) {
        const top = activeOption.offsetTop;
        const bottom = top + activeOption.offsetHeight;
        if (top < list.scrollTop) list.scrollTop = Math.max(0, top - 4);
        else if (bottom > list.scrollTop + list.clientHeight) {
          list.scrollTop = bottom - list.clientHeight + 4;
        }
      }
    }

    function sync() {
      const value = input.value.trim();
      getOptions().forEach((option) => {
        const selected = option.dataset[valueAttr] === value;
        option.classList.toggle('is-selected', selected);
        option.setAttribute('aria-selected', selected ? 'true' : 'false');
      });
      if (isOpen()) {
        activeIndex = -1;
        updateActive();
      }
    }

    function open(notifyOpen = false) {
      if (input.disabled || !menu.hidden) return;
      menu.hidden = false;
      root.classList.add('is-open');
      input.setAttribute('aria-expanded', 'true');
      toggle.setAttribute('aria-expanded', 'true');
      const value = input.value.trim();
      const options = getOptions();
      activeIndex = options.findIndex((option) => option.dataset[valueAttr] === value);
      updateActive(true);
      // 仅用户主动展开时通知（例如端口下拉展开时自动刷新列表）；内部重绘保持菜单不重复刷新
      if (notifyOpen && typeof onOpen === 'function') onOpen();
    }

    function close() {
      if (menu.hidden) {
        activeIndex = -1;
        return;
      }
      menu.hidden = true;
      root.classList.remove('is-open');
      input.setAttribute('aria-expanded', 'false');
      toggle.setAttribute('aria-expanded', 'false');
      activeIndex = -1;
      updateActive();
    }

    function commit(value) {
      input.value = String(value);
      sync();
      close();
      if (typeof onChange === 'function') onChange();
      // 触屏设备不主动聚焦输入框，避免选完后弹出软键盘遮挡后续参数
      if (window.matchMedia && !window.matchMedia('(pointer: coarse)').matches) {
        input.focus({ preventScroll: true });
      }
    }

    function handleInputKeydown(event) {
      if (input.disabled) return;
      const menuOpen = isOpen();
      const options = getOptions();

      if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
        event.preventDefault();
        if (!options.length) {
          if (!menuOpen) open(true);
          return;
        }
        if (!menuOpen) {
          open(true);
          if (event.key === 'ArrowUp') {
            activeIndex = activeIndex >= 0
              ? (activeIndex - 1 + options.length) % options.length
              : options.length - 1;
          } else if (activeIndex < 0) {
            activeIndex = 0;
          }
          updateActive(true);
          return;
        }
        const delta = event.key === 'ArrowDown' ? 1 : -1;
        if (activeIndex < 0) activeIndex = delta > 0 ? 0 : options.length - 1;
        else activeIndex = (activeIndex + delta + options.length) % options.length;
        updateActive(true);
        return;
      }

      if (!menuOpen) {
        if (selectOnly && (event.key === 'Enter' || event.key === ' ')) {
          event.preventDefault();
          open(true);
        }
        return;
      }

      if (event.key === 'Enter') {
        event.preventDefault();
        if (activeIndex >= 0 && options[activeIndex]) {
          commit(options[activeIndex].dataset[valueAttr]);
        } else {
          close();
        }
        return;
      }
      if (event.key === 'Escape') {
        event.preventDefault();
        event.stopPropagation();
        close();
        return;
      }
      if (event.key === 'Tab') close();
    }

    function handleToggleKeydown(event) {
      if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
        event.preventDefault();
        input.focus();
        if (!isOpen()) open(true);
        if (event.key !== 'ArrowUp') return;
        const options = getOptions();
        if (!options.length) return;
        const selectedIndex = options.findIndex((option) => option.dataset[valueAttr] === input.value.trim());
        activeIndex = selectedIndex >= 0 ? selectedIndex : options.length - 1;
        updateActive(true);
      } else if (event.key === 'Escape' && isOpen()) {
        event.preventDefault();
        close();
      }
    }

    if (selectOnly) {
      input.addEventListener('click', () => {
        if (input.disabled) return;
        if (!isOpen()) open(true);
      });
    }
    input.addEventListener('input', () => {
      if (selectOnly) return;
      if (isOpen()) close();
      sync();
      if (typeof onChange === 'function') onChange();
    });
    input.addEventListener('change', () => {
      sync();
      if (typeof onChange === 'function') onChange();
    });
    input.addEventListener('keydown', handleInputKeydown);
    toggle.addEventListener('click', () => {
      if (toggle.disabled) return;
      if (isOpen()) close();
      else open(true);
    });
    toggle.addEventListener('keydown', handleToggleKeydown);
    list.addEventListener('click', (event) => {
      const target = event.target;
      const option = target && typeof target.closest === 'function' ? target.closest(optionSelector) : null;
      if (option && list.contains(option)) commit(option.dataset[valueAttr]);
    });
    document.addEventListener('pointerdown', (event) => {
      if (isOpen() && !root.contains(event.target)) close();
    });

    return { open, close, sync, isOpen, getOptions };
  }

  function setupComboboxes() {
    portCombobox = setupCombobox({
      rootId: 'portCombobox',
      inputId: 'portInput',
      toggleId: 'portDropdownBtn',
      menuId: 'portMenu',
      listId: 'portListbox',
      optionSelector: '.port-option',
      valueAttr: 'port',
      onChange: updatePortMeta,
      onOpen: () => refreshPorts(),
      selectOnly: true,
    });
    baudCombobox = setupCombobox({
      rootId: 'baudCombobox',
      inputId: 'baudrateInput',
      toggleId: 'baudDropdownBtn',
      menuId: 'baudMenu',
      listId: 'baudListbox',
      optionSelector: '.baud-option',
      valueAttr: 'baud',
    });
    baudCombobox.sync();
  }

  function updateFlowSummary() {
    const active = [];
    if ($('rtsctsInput').checked) active.push('RTS/CTS');
    if ($('xonxoffInput').checked) active.push('XON/XOFF');
    if ($('dsrdtrInput').checked) active.push('DSR/DTR');
    $('flowSummary').textContent = active.length ? active.join(' · ') : '无流控';
  }

  // ---------------------------------------------------------------------
  // API 与鉴权
  // ---------------------------------------------------------------------

  function setAuthError(message) {
    $('authError').textContent = message || '';
  }

  function syncPageInert() {
    const page = document.querySelector('.page');
    if (!page) return;
    const modalOpen = !$('authModal').hidden
      || !$('guideModal').hidden
      || !$('copyModal').hidden
      || !$('fileModal').hidden
      || !$('transferLogModal').hidden;
    if (modalOpen) page.setAttribute('inert', '');
    else page.removeAttribute('inert');
  }

  function showAuthModal(message = '') {
    state.authModalOpen = true;
    setAuthError(message);
    $('authInput').value = '';
    $('authRemember').checked = state.authRemember !== false;
    $('authModal').hidden = false;
    syncPageInert();
    setLiveState('offline', '实时通道未连接');
    setTimeout(() => $('authInput').focus(), 40);
  }

  function onUnauthorized() {
    state.ready = false;
    state.apiKey = '';
    stopRealtime();
    clearStoredApiKey();
    if (!state.authModalOpen) {
      showAuthModal('访问密钥无效或已失效，请重新输入');
    }
  }

  async function api(path, options = {}) {
    const method = options.method || 'GET';
    const headers = { ...(options.headers || {}) };
    if (options.body !== undefined) headers['Content-Type'] = 'application/json';
    if (state.apiKey) headers['X-API-Key'] = state.apiKey;

    let response;
    try {
      response = await fetch(path, {
        method,
        headers,
        body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
        cache: 'no-store',
      });
    } catch (_) {
      throw new ApiError('无法连接到后端服务，请确认服务仍在运行', 0, null);
    }

    let payload = null;
    const contentType = response.headers.get('content-type') || '';
    if (contentType.includes('json')) {
      try {
        payload = await response.json();
      } catch (_) {
        payload = null;
      }
    }

    if (!response.ok) {
      if (response.status === 401) onUnauthorized();
      let message = '';
      if (payload) {
        if (typeof payload.error === 'string') message = payload.error;
        else if (typeof payload.detail === 'string') message = payload.detail;
        else if (Array.isArray(payload.detail)) {
          message = payload.detail
            .map((item) => {
              const loc = Array.isArray(item.loc) ? item.loc.slice(1).join('.') : '';
              return `${loc ? `${loc}: ` : ''}${item.msg || '参数错误'}`;
            })
            .join('；');
        }
      }
      throw new ApiError(message || `请求失败（HTTP ${response.status}）`, response.status, payload);
    }
    return payload;
  }

  async function handleAuthSubmit(event) {
    event.preventDefault();
    const key = $('authInput').value.trim();
    if (!key) {
      setAuthError('请输入访问密钥');
      $('authInput').focus();
      return;
    }
    const button = $('authSubmitBtn');
    button.disabled = true;
    button.classList.add('is-busy');
    setAuthError('');
    try {
      const response = await fetch('/api/info', {
        headers: { 'X-API-Key': key },
        cache: 'no-store',
      });
      if (response.status === 401) {
        setAuthError('访问密钥不正确，请检查后重试');
        return;
      }
      if (!response.ok) {
        setAuthError(`验证失败（HTTP ${response.status}）`);
        return;
      }
      const info = await response.json();
      state.apiKey = key;
      state.info = info;
      state.authRequired = Boolean(info.auth_required);
      state.authRemember = $('authRemember').checked;
      storeApiKey(key, state.authRemember);
      state.authModalOpen = false;
      $('authModal').hidden = true;
      syncPageInert();
      applyInfo(info);
      try {
        await loadServerData();
      } catch (err) {
        if (!(err instanceof ApiError && err.status === 401)) {
          showToast(err.message || '加载数据失败', 'error');
        }
        return;
      }
      showToast('验证成功，已连接服务', 'success');
      startRealtime();
    } catch (_) {
      setAuthError('无法连接到后端服务，请确认服务仍在运行');
    } finally {
      button.disabled = false;
      button.classList.remove('is-busy');
    }
  }

  // ---------------------------------------------------------------------
  // 服务信息与 MCP 面板
  // ---------------------------------------------------------------------

  function isLocalUrl(url) {
    try {
      const host = new URL(url).hostname.toLowerCase();
      return host === 'localhost' || host === '127.0.0.1' || host === '::1' || host === '[::1]';
    } catch (_) {
      return false;
    }
  }

  function applyInfo(info) {
    state.info = info || {};
    const infoData = state.info;
    if (infoData.version) $('versionLabel').textContent = `v${infoData.version}`;
    state.authRequired = Boolean(infoData.auth_required);

    const originMcp = `${window.location.origin}/mcp`;
    const rawUrls = Array.isArray(infoData.mcp_urls) ? infoData.mcp_urls : [];
    const all = [];
    const add = (url) => {
      if (typeof url === 'string' && url && !all.includes(url)) all.push(url);
    };
    add(originMcp);
    rawUrls.forEach(add);

    let ordered;
    if (isLocalUrl(originMcp)) {
      ordered = [...all.filter((url) => !isLocalUrl(url)), ...all.filter((url) => isLocalUrl(url))];
    } else {
      ordered = [originMcp, ...all.filter((url) => url !== originMcp)];
    }
    if (!ordered.length) ordered = [originMcp];
    state.mcpUrls = ordered;
    state.mcpUrl = ordered[0];

    const select = $('mcpUrlSelect');
    select.textContent = '';
    ordered.forEach((url) => {
      const option = document.createElement('option');
      option.value = url;
      option.textContent = `${url}${isLocalUrl(url) ? '（本机）' : '（局域网）'}`;
      select.appendChild(option);
    });
    select.value = state.mcpUrl;

    const hasDocs = Boolean(infoData.endpoints && infoData.endpoints.docs);
    const guideDocs = $('guideDocsLink');
    if (guideDocs) guideDocs.hidden = !hasDocs;
    const guideOpenApi = $('guideOpenApiLink');
    if (guideOpenApi) guideOpenApi.hidden = !hasDocs;

    renderMcpSnippet();
    renderGuide();
  }

  function renderMcpSnippet() {
    if (!state.mcpUrl) return;
    const entry = { type: 'http', url: state.mcpUrl };
    if (state.authRequired) {
      entry.headers = { 'X-API-Key': state.apiKey || '<访问密钥>' };
    }
    const config = { mcpServers: { 'serial-mcp': entry } };
    $('mcpSnippetCode').textContent = JSON.stringify(config, null, 2);
  }

  function renderGuide() {
    const key = state.apiKey || '<访问密钥>';
    const baseUrl = state.mcpUrl ? state.mcpUrl.replace(/\/mcp$/, '') : window.location.origin;
    const mcpUrl = state.mcpUrl || `${window.location.origin}/mcp`;

    document.querySelectorAll('[data-fill="base-url"]').forEach((node) => {
      node.textContent = baseUrl;
    });

    const mcpLines = [
      `curl -X POST "${mcpUrl}" \\`,
      '  -H "Content-Type: application/json" \\',
      '  -H "Accept: application/json, text/event-stream" \\',
    ];
    if (state.authRequired) mcpLines.push(`  -H "X-API-Key: ${key}" \\`);
    mcpLines.push(`  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}'`);
    $('guideMcpCurl').textContent = mcpLines.join('\n');

    const restLines = [
      `curl -X POST "${baseUrl}/api/serial/write" \\`,
      '  -H "Content-Type: application/json" \\',
    ];
    if (state.authRequired) restLines.push(`  -H "X-API-Key: ${key}" \\`);
    restLines.push(`  -d '{"data":"AT","line_ending":"crlf"}'`);
    $('guideRestCurl').textContent = restLines.join('\n');

    const stdioConfig = {
      mcpServers: {
        'serial-mcp': {
          command: 'uv',
          args: [
            'run',
            '--directory',
            '<项目目录>',
            'serial-mcp',
            '--stdio',
            '--api-key',
            key,
          ],
        },
      },
    };
    $('guideStdioConfig').textContent = JSON.stringify(stdioConfig, null, 2);
    syncMcpModeView();
  }

  function syncMcpModeView() {
    const select = $('mcpModeSelect');
    const mode = select && select.value === 'stdio' ? 'stdio' : 'http';
    state.mcpMode = mode;
    const httpConfig = $('mcpHttpConfig');
    const stdioConfig = $('mcpStdioConfig');
    if (httpConfig) httpConfig.hidden = mode !== 'http';
    if (stdioConfig) stdioConfig.hidden = mode !== 'stdio';
  }

  // ---------------------------------------------------------------------
  // 状态与表单
  // ---------------------------------------------------------------------

  function liveConfigSignature(status) {
    const cfg = status && status.connected ? status.config : null;
    if (!status || !cfg) return '';
    return [
      status.port || '',
      cfg.baudrate,
      cfg.bytesize,
      cfg.parity,
      cfg.stopbits,
      cfg.xonxoff ? 1 : 0,
      cfg.rtscts ? 1 : 0,
      cfg.dsrdtr ? 1 : 0,
    ].join('|');
  }

  function applyLiveStatusToForm(status) {
    const cfg = status.config;
    if (!cfg) return;
    if (status.port) renderPortOptions(status.port);
    $('baudrateInput').value = String(cfg.baudrate);
    $('bytesizeSelect').value = String(cfg.bytesize);
    $('paritySelect').value = cfg.parity;
    $('stopbitsSelect').value = String(cfg.stopbits);
    $('rtsctsInput').checked = Boolean(cfg.rtscts);
    $('xonxoffInput').checked = Boolean(cfg.xonxoff);
    $('dsrdtrInput').checked = Boolean(cfg.dsrdtr);
    if (baudCombobox) {
      baudCombobox.close();
      baudCombobox.sync();
    }
    updateFlowSummary();
    state.config = {
      port: status.port || getSelectedPort(),
      baudrate: cfg.baudrate,
      bytesize: cfg.bytesize,
      parity: cfg.parity,
      stopbits: cfg.stopbits,
      xonxoff: Boolean(cfg.xonxoff),
      rtscts: Boolean(cfg.rtscts),
      dsrdtr: Boolean(cfg.dsrdtr),
    };
    safeSet(localStorage, KEYS.config, JSON.stringify(state.config));
    updatePortMeta();
  }

  function syncFormDisabled() {
    const locked = Boolean(state.status && state.status.connected) || state.busy;
    ['portInput', 'baudrateInput', 'bytesizeSelect', 'paritySelect', 'stopbitsSelect', 'rtsctsInput', 'xonxoffInput', 'dsrdtrInput'].forEach((id) => {
      $(id).disabled = locked;
    });
    $('portDropdownBtn').disabled = locked;
    $('baudDropdownBtn').disabled = locked;
    if (locked) {
      if (portCombobox) portCombobox.close();
      if (baudCombobox) baudCombobox.close();
    }
  }

  function refreshConnectButton() {
    const button = $('connectBtn');
    const connected = Boolean(state.status && state.status.connected);
    const hasPort = Boolean(getSelectedPort());
    const label = $('connectBtnLabel');
    let cls = 'btn btn-connect ';
    if (state.busy) {
      cls += 'btn-ghost is-busy';
      label.textContent = state.busyAction === 'disconnect' ? '断开中…' : '连接中…';
    } else if (connected) {
      cls += 'btn-danger';
      label.textContent = '断开连接';
    } else {
      cls += 'btn-primary';
      label.textContent = '连接串口';
    }
    button.className = cls;
    button.disabled = state.busy || (!connected && !hasPort);
    button.title = !state.busy && !connected && !hasPort ? '请先选择串口' : '';
  }

  const statLedTimers = { rx: 0, tx: 0 };
  const statLedLastTrigger = { rx: 0, tx: 0 };

  function flashStatLed(direction) {
    if (direction !== 'rx' && direction !== 'tx') return;
    const dot = document.querySelector(`.led-${direction}`);
    if (!dot) return;
    statLedLastTrigger[direction] = Date.now();
    dot.classList.add('is-blinking');
    clearTimeout(statLedTimers[direction]);
    statLedTimers[direction] = setTimeout(() => {
      statLedTimers[direction] = 0;
      dot.classList.remove('is-blinking');
    }, 380);
  }

  function flashEventDirection(event) {
    if (!event) return;
    const direction = event.direction === 'rx' || event.direction === 'tx' ? event.direction : '';
    if (!direction) return;
    if (event.size !== undefined && !(Number(event.size) > 0)) return;
    flashStatLed(direction);
  }

  function updateStatus(status, options = {}) {
    if (!status) return;
    const previous = state.status;
    const wasConnected = Boolean(previous && previous.connected);
    const previousError = (previous && previous.last_error) || '';
    const previousRx = Number(previous && previous.rx_bytes) || 0;
    const previousTx = Number(previous && previous.tx_bytes) || 0;
    const nextRx = Number(status.rx_bytes) || 0;
    const nextTx = Number(status.tx_bytes) || 0;
    const sameLiveSession = Boolean(
      previous
      && previous.connected
      && status.connected
      && previous.port === status.port,
    );
    state.status = status;
    // WebSocket 未覆盖到或合并刷新时，用字节计数变化兜底触发小圆点闪动
    if (sameLiveSession && nextRx > previousRx && Date.now() - statLedLastTrigger.rx > 500) {
      flashStatLed('rx');
    }
    if (sameLiveSession && nextTx > previousTx && Date.now() - statLedLastTrigger.tx > 500) {
      flashStatLed('tx');
    }

    if (!options.silent && wasConnected && !status.connected && status.last_error && status.last_error !== previousError) {
      showToast(status.last_error, 'error', 5200);
    }

    const connected = Boolean(status.connected);
    document.body.dataset.connected = connected ? 'true' : 'false';

    const pill = $('serialPill');
    const showStatusPill = connected || Boolean(status.last_error);
    pill.hidden = !showStatusPill;
    pill.classList.toggle('is-online', connected);
    pill.classList.toggle('is-error', !connected && Boolean(status.last_error));
    $('serialPillText').textContent = connected ? `${status.port} 已连接` : (status.last_error ? '连接异常' : '串口未连接');

    const chip = $('activePortChip');
    chip.hidden = !connected;
    chip.textContent = connected ? `${status.port} · ${formatConfig(status.config)}` : '';
    chip.classList.toggle('is-online', connected);
    chip.title = connected ? `${status.port} ${formatConfig(status.config)}` : '';

    ['dtr', 'rts'].forEach((name) => {
      const toggle = $(`${name}Toggle`);
      const label = $(`${name}State`);
      const value = status[name];
      const known = typeof value === 'boolean';
      const pinName = name.toUpperCase();
      toggle.setAttribute('aria-checked', known && value ? 'true' : 'false');
      toggle.disabled = !connected || !known;
      label.textContent = connected ? (known ? (value ? '高' : '低') : '—') : '—';
      toggle.title = connected && known
        ? `${pinName} 信号线：${value ? '高' : '低'}（点击切换）`
        : (connected ? `${pinName} 信号线状态未知` : `请先连接串口后控制 ${pinName}`);
      toggle.setAttribute('aria-label', connected && known
        ? `切换 ${pinName}，当前${value ? '高' : '低'}`
        : `切换 ${pinName}`);
    });

    $('rxStat').textContent = formatBytes(status.rx_bytes);
    $('rxStat').title = `${Number(status.rx_bytes) || 0} 字节`;
    $('txStat').textContent = formatBytes(status.tx_bytes);
    $('txStat').title = `${Number(status.tx_bytes) || 0} 字节`;

    $('quickChips').classList.toggle('is-offline', !connected);

    // MCP / REST / 其他客户端打开串口或热修改参数时，把真实端口与串口参数同步回左侧表单
    const signature = liveConfigSignature(status);
    if (signature && signature !== state.liveFormSignature) {
      applyLiveStatusToForm(status);
      state.liveFormSignature = signature;
    } else if (!signature) {
      state.liveFormSignature = '';
    }

    if (!connected) {
      resetTerminalInputQueue();
    }
    applyServerPeriodic(status.periodic);

    syncFormDisabled();
    refreshConnectButton();
    updateComposerPreview();
    updateConnectionCollapse();
    updateEmptyState(countVisibleEvents());
  }

  // ---------------------------------------------------------------------
  // 移动端连接折叠：连接后自动收起设置区，让终端直接出现在首屏
  // ---------------------------------------------------------------------

  function isMobileLayout() {
    return state.mobileMedia ? state.mobileMedia.matches : window.innerWidth <= 760;
  }

  function updateConnectionCollapse() {
    const panel = document.querySelector('.connection-panel');
    if (!panel) return;
    const connected = Boolean(state.status && state.status.connected);
    if (!connected) state.mobileConnExpanded = false;
    const mobile = isMobileLayout();
    const collapsed = Boolean(mobile && connected && !state.mobileConnExpanded);
    panel.classList.toggle('is-collapsed', collapsed);
    if (collapsed) closeFilePanel();
    $('connCollapsed').hidden = !collapsed;
    $('connectionForm').hidden = collapsed;
    $('connCollapseBtn').hidden = !(mobile && connected && !collapsed);
    $('connCollapsedChip').textContent = connected && state.status.config
      ? `${state.status.port} · ${formatConfig(state.status.config)}`
      : '未连接';
  }

  function setupMobileConnection() {
    state.mobileMedia = window.matchMedia ? window.matchMedia('(max-width: 760px)') : null;
    const onChange = () => updateConnectionCollapse();
    if (state.mobileMedia) {
      if (typeof state.mobileMedia.addEventListener === 'function') {
        state.mobileMedia.addEventListener('change', onChange);
      } else if (typeof state.mobileMedia.addListener === 'function') {
        state.mobileMedia.addListener(onChange);
      }
    }
    updateConnectionCollapse();
  }

  async function refreshStatusQuiet() {
    if (!state.ready || state.authModalOpen) return;
    try {
      const status = await api('/api/serial/status');
      if (status) updateStatus(status, { silent: true });
    } catch (_) {
      /* 网络抖动或 401 已由 api() 处理 */
    }
  }

  function scheduleStatusRefresh() {
    if (state.statusRefreshTimer || !state.ready) return;
    state.statusRefreshTimer = setTimeout(async () => {
      state.statusRefreshTimer = null;
      await refreshStatusQuiet();
    }, 260);
  }

  // ---------------------------------------------------------------------
  // 端口与连接
  // ---------------------------------------------------------------------

  function getSelectedPort() {
    return ($('portInput').value || '').trim();
  }

  function portPriority(port) {
    const description = String(port.description || '');
    const hwid = String(port.hwid || '');
    if (/^BTHENUM/i.test(hwid) || /蓝牙|bluetooth/i.test(description)) return 0;
    if (/^USB/i.test(hwid) || /USB|CH34|CP210|FTDI|FT232|PL2303|ACM|UART/i.test(description)) return 2;
    return 1;
  }

  function portDescriptionText(port) {
    const device = String(port.device || '');
    let description = String(port.description || '').trim();
    if (description && device) {
      const escaped = device.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
      description = description.replace(new RegExp(`\\s*\\(${escaped}\\)\\s*$`, 'i'), '').trim();
    }
    if (!description || description.toLowerCase() === device.toLowerCase()) return '';
    return description;
  }

  function portOptionLabel(port) {
    const device = String(port.device || '');
    const description = portDescriptionText(port);
    return description ? `${device} · ${description}` : device;
  }

  function renderPortOptions(preferredPort) {
    const input = $('portInput');
    const list = $('portListbox');
    const previous = preferredPort !== undefined ? String(preferredPort || '').trim() : getSelectedPort();
    // 真实 USB 转串口设备排在前面，蓝牙虚拟串口排后面
    const orderedPorts = [...state.ports].sort((a, b) => portPriority(b) - portPriority(a));

    const connectedPort = state.status && state.status.connected ? String(state.status.port || '') : '';
    let current = previous;
    let autoPicked = false;
    if (orderedPorts.length > 0) {
      const exists = orderedPorts.some((port) => String(port.device || '') === current);
      if (!exists && !(connectedPort && current === connectedPort)) {
        current = String(orderedPorts[0].device || '');
        autoPicked = true;
      }
    } else if (!(connectedPort && current === connectedPort)) {
      current = '';
    }

    const wasOpen = Boolean(portCombobox && portCombobox.isOpen());
    if (portCombobox) portCombobox.close();
    input.value = current;
    list.textContent = '';

    orderedPorts.forEach((port, index) => {
      const device = String(port.device || '');
      const option = document.createElement('button');
      option.type = 'button';
      option.className = 'port-option';
      option.id = `portOpt-${index}`;
      option.dataset.port = device;
      option.setAttribute('role', 'option');
      option.setAttribute('aria-selected', 'false');
      option.tabIndex = -1;

      const text = document.createElement('span');
      text.className = 'port-option-text';
      const deviceSpan = document.createElement('span');
      deviceSpan.className = 'port-option-device';
      deviceSpan.textContent = device;
      text.appendChild(deviceSpan);
      const description = portDescriptionText(port);
      if (description) {
        const descSpan = document.createElement('span');
        descSpan.className = 'port-option-desc';
        descSpan.textContent = description;
        text.appendChild(descSpan);
      }
      option.appendChild(text);
      option.title = portOptionLabel(port);
      list.appendChild(option);
    });

    if (!orderedPorts.length) {
      const empty = document.createElement('div');
      empty.className = 'combobox-empty';
      empty.textContent = '未扫描到可用串口，请检查设备连接后点击箭头重新扫描';
      list.appendChild(empty);
    }

    if (autoPicked) state.config.port = current;
    if (portCombobox) {
      portCombobox.sync();
      // 自动刷新返回时若下拉仍处于展开状态，则保持展开并重新高亮当前值
      if (wasOpen) portCombobox.open();
    }
    updatePortMeta();
  }

  function updatePortMeta() {
    const meta = $('portMeta');
    const typed = getSelectedPort();
    const match = state.ports.find((port) => port.device === typed);
    meta.classList.remove('is-warn');
    if (match) {
      meta.textContent = portDescriptionText(match) || '已选择端口';
      meta.title = portOptionLabel(match);
    } else if (!typed) {
      meta.textContent = state.ports.length
        ? `检测到 ${state.ports.length} 个串口，请选择`
        : '未扫描到串口，点击箭头刷新';
      meta.title = '';
    } else {
      meta.textContent = '端口不在当前扫描列表中';
      meta.title = '';
    }
    refreshConnectButton();
  }

  async function refreshPorts() {
    if (state.portsRefreshing) return;
    state.portsRefreshing = true;
    const root = $('portCombobox');
    root.classList.add('is-loading');
    root.setAttribute('aria-busy', 'true');
    try {
      const payload = await api('/api/ports');
      applyPorts(payload);
    } catch (_) {
      // 自动刷新失败时保留当前缓存列表，不打断下拉选择
    } finally {
      state.portsRefreshing = false;
      root.classList.remove('is-loading');
      root.removeAttribute('aria-busy');
      syncFormDisabled();
    }
  }

  function applyPorts(payload) {
    state.ports = Array.isArray(payload && payload.ports) ? payload.ports : [];
    renderPortOptions();
  }

  async function loadServerData() {
    const [info, portsPayload, status, filesPayload] = await Promise.all([
      api('/api/info'),
      api('/api/ports'),
      api('/api/serial/status'),
      api('/api/files'),
    ]);
    state.ready = true;
    applyInfo(info);
    applyPorts(portsPayload);
    state.config.port = getSelectedPort();
    updateStatus(status);
    applyFilesPayload(filesPayload);
  }

  async function handleConnectionSubmit(event) {
    event.preventDefault();
    if (state.busy) return;
    if (state.status && state.status.connected) {
      await disconnectSerial();
      return;
    }
    let cfg;
    try {
      cfg = readFormConfig();
    } catch (err) {
      showToast(err.message, 'error');
      return;
    }
    if (!cfg.port) {
      showToast('请选择串口端口', 'error');
      $('portInput').focus();
      return;
    }
    state.busy = true;
    state.busyAction = 'connect';
    syncFormDisabled();
    refreshConnectButton();
    try {
      const status = await api('/api/serial/open', { method: 'POST', body: cfg });
      state.config = { ...cfg };
      safeSet(localStorage, KEYS.config, JSON.stringify(state.config));
      updateStatus(status);
      showToast(`已连接 ${status.port} · ${formatConfig(status.config)}`, 'success');
    } catch (err) {
      showToast(err.message || '打开串口失败', 'error', 5200);
      await refreshStatusQuiet();
    } finally {
      state.busy = false;
      state.busyAction = null;
      syncFormDisabled();
      refreshConnectButton();
      updateComposerPreview();
    }
  }

  async function disconnectSerial() {
    state.busy = true;
    state.busyAction = 'disconnect';
    syncFormDisabled();
    refreshConnectButton();
    try {
      const status = await api('/api/serial/close', { method: 'POST' });
      updateStatus(status);
      showToast('串口已断开，端口已释放', 'info');
    } catch (err) {
      showToast(err.message || '断开串口失败', 'error');
      await refreshStatusQuiet();
    } finally {
      state.busy = false;
      state.busyAction = null;
      syncFormDisabled();
      refreshConnectButton();
      updateComposerPreview();
    }
  }

  async function toggleSignal(name) {
    if (!state.status || !state.status.connected || state.signalBusy) return;
    const current = state.status[name];
    if (typeof current !== 'boolean') {
      showToast(`无法读取 ${name.toUpperCase()} 当前状态`, 'error');
      return;
    }
    state.signalBusy = name;
    const toggle = $(`${name}Toggle`);
    toggle.disabled = true;
    try {
      const status = await api('/api/serial/control', { method: 'POST', body: { [name]: !current } });
      updateStatus(status);
      showToast(`${name.toUpperCase()} 已${!current ? '置高' : '拉低'}`, 'success', 2000);
    } catch (err) {
      showToast(err.message || `控制 ${name.toUpperCase()} 失败`, 'error');
      await refreshStatusQuiet();
    } finally {
      state.signalBusy = null;
      updateStatus(state.status, { silent: true });
    }
  }

  // ---------------------------------------------------------------------
  // 实时通道（WebSocket）
  // ---------------------------------------------------------------------

  function setLiveState(liveState, text) {
    const indicator = $('liveIndicator');
    indicator.dataset.state = liveState;
    const defaults = {
      online: '实时通道已连接',
      connecting: '实时通道连接中…',
      offline: '实时通道未连接',
    };
    const label = text || defaults[liveState] || '';
    $('liveText').textContent = label;
    indicator.title = label;
  }

  function scheduleReconnect() {
    clearTimeout(state.wsReconnectTimer);
    const delay = Math.min(1000 * Math.pow(1.6, state.wsReconnectAttempt), 8000);
    state.wsReconnectAttempt += 1;
    state.wsReconnectTimer = setTimeout(() => {
      state.wsReconnectTimer = null;
      connectWS();
    }, delay);
  }

  function connectWS() {
    if (!state.wsWanted) return;
    const afterId = Math.max(state.lastEventId || 0, state.clearedUpToId || 0);
    const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    const url = `${protocol}//${window.location.host}/ws/terminal${afterId > 0 ? `?after_id=${afterId}` : ''}`;

    let ws;
    try {
      ws = new WebSocket(url);
    } catch (_) {
      state.hadWsDrop = true;
      setLiveState('connecting', '实时通道重连中…');
      scheduleReconnect();
      return;
    }
    state.ws = ws;
    setLiveState('connecting', state.hadWsDrop ? '实时通道重连中…' : '实时通道连接中…');

    ws.onopen = () => {
      if (state.ws !== ws) return;
      if (state.authRequired) {
        try {
          ws.send(JSON.stringify({ type: 'auth', token: state.apiKey || '' }));
        } catch (_) {
          /* onclose 会处理 */
        }
      }
    };

    ws.onmessage = (event) => {
      if (state.ws !== ws) return;
      let message;
      try {
        message = JSON.parse(event.data);
      } catch (_) {
        return;
      }
      handleWsMessage(message);
    };

    ws.onerror = () => {
      /* 错误后浏览器会触发 onclose */
    };

    ws.onclose = (event) => {
      if (state.ws !== ws) return;
      state.ws = null;
      state.wsConnected = false;
      if (event.code === WS_CLOSE_UNAUTHORIZED) {
        onUnauthorized();
        return;
      }
      if (!state.wsWanted) {
        setLiveState('offline', '实时通道未连接');
        return;
      }
      state.hadWsDrop = true;
      setLiveState('connecting', '实时通道重连中…');
      scheduleReconnect();
    };
  }

  function startRealtime() {
    state.wsWanted = true;
    state.wsReconnectAttempt = 0;
    state.hadWsDrop = false;
    clearTimeout(state.wsReconnectTimer);
    state.wsReconnectTimer = null;
    if (state.ws) {
      const old = state.ws;
      state.ws = null;
      old.onopen = old.onmessage = old.onclose = old.onerror = null;
      try {
        old.close(1000);
      } catch (_) {
        /* ignore */
      }
    }
    connectWS();
  }

  function stopRealtime() {
    state.wsWanted = false;
    clearTimeout(state.wsReconnectTimer);
    state.wsReconnectTimer = null;
    if (state.ws) {
      const ws = state.ws;
      state.ws = null;
      ws.onopen = ws.onmessage = ws.onclose = ws.onerror = null;
      try {
        ws.close(1000);
      } catch (_) {
        /* ignore */
      }
    }
    state.wsConnected = false;
    setLiveState('offline', '实时通道未连接');
  }

  function handleWsMessage(message) {
    if (!message || typeof message !== 'object') return;
    switch (message.type) {
      case 'snapshot':
        handleSnapshot(message);
        break;
      case 'status':
        updateStatus(message.status);
        break;
      case 'periodic':
        applyServerPeriodic(message.periodic);
        break;
      case 'file_transfer':
        applyFileTransfer(message.transfer);
        break;
      case 'files_changed':
        if (message.payload) applyFilesPayload(message.payload);
        else loadFiles({ silent: true }).catch(() => {});
        break;
      case 'data':
        handleDataEvent(message);
        break;
      case 'history_cleared':
        clearTerminalLocal(message.last_id);
        break;
      case 'error':
        showToast(message.message || '实时通道返回错误', 'error');
        break;
      case 'ping':
      case 'pong':
        break;
      default:
        break;
    }
  }

  function handleSnapshot(message) {
    state.wsConnected = true;
    state.wsReconnectAttempt = 0;
    setLiveState('online');
    if (message.server && message.server.version) {
      $('versionLabel').textContent = `v${message.server.version}`;
    }
    const added = mergeEvents(Array.isArray(message.events) ? message.events : []);
    updateStatus(message.status);

    if (state.hadWsDrop && state.hadSnapshot) {
      showToast('实时通道已恢复', 'success', 2400);
    }
    state.hadWsDrop = false;
    state.hadSnapshot = true;

    if (state.paused) {
      state.pendingCount += added;
      updatePauseBanner();
      updateFilterCount(countVisibleEvents());
    } else {
      renderTerminal();
    }
  }

  // ---------------------------------------------------------------------
  // 事件过滤、来源标识与高性能终端渲染
  // ---------------------------------------------------------------------

  const EMPTY_DISCONNECTED_TITLE = '请先连接串口';
  const EMPTY_DISCONNECTED_DESC_HTML = '选择端口与参数并连接后，设备收发的数据会实时显示在这里。<br>网页与局域网 MCP 共用同一个串口连接。';
  const EMPTY_CONNECTED_TITLE = '等待串口数据';
  const EMPTY_CONNECTED_DESC_HTML = '串口已连接，设备收发的数据会实时显示在这里。<br>点击终端区域即可直接键盘输入；需要 HEX 或多行内容时可展开「高级发送」。';

  function sourceLabelFor(source) {
    if (!source) return '';
    const key = String(source);
    return SOURCE_LABELS[key] || (key.length > 12 ? key.slice(0, 12) : key);
  }

  function eventSourceLabel(event) {
    return event && event.direction === 'tx' ? sourceLabelFor(event.source || 'api') : '';
  }

  function isFilterActive() {
    return Boolean(state.searchQuery.trim()) || state.directionFilter !== 'all';
  }

  function eventMatches(event) {
    if (!event) return false;
    if (state.directionFilter !== 'all' && event.direction !== state.directionFilter) return false;
    const query = state.searchQuery.trim().toLowerCase();
    if (!query) return true;
    const text = String(event.text || '').toLowerCase();
    const hex = String(event.hex || '').toLowerCase();
    if (text.includes(query) || hex.includes(query)) return true;
    const compactQuery = query.replace(/\s+/g, '');
    if (compactQuery && /^[0-9a-f]+$/.test(compactQuery)) {
      return hex.replace(/\s+/g, '').includes(compactQuery);
    }
    return false;
  }

  function isRenderableEvent(event) {
    // 直接键盘输入由设备回显自然显示在终端流中，终端视图不再额外插入 TX 行
    return !(state.viewMode === 'terminal' && event.direction === 'tx' && event.source === 'terminal');
  }

  function shouldRenderEvent(event) {
    return isRenderableEvent(event) && eventMatches(event);
  }

  function countVisibleEvents() {
    let count = 0;
    for (const event of state.events) {
      if (shouldRenderEvent(event)) count += 1;
    }
    return count;
  }

  function mergeEvents(incoming) {
    const existing = new Set(state.events.map((event) => event.id));
    let added = 0;
    for (const event of incoming) {
      if (!event || typeof event.id !== 'number' || !Number.isFinite(event.id)) continue;
      if (event.id > state.lastEventId) state.lastEventId = event.id;
      if (event.id <= state.clearedUpToId || existing.has(event.id)) continue;
      existing.add(event.id);
      state.events.push(event);
      added += 1;
    }
    state.events.sort((a, b) => a.id - b.id);
    if (state.events.length > MAX_EVENTS) {
      state.events.splice(0, state.events.length - MAX_EVENTS);
    }
    return added;
  }

  function appendHighlighted(container, text, query) {
    if (!query) {
      container.textContent = text;
      return;
    }
    const lowerText = text.toLowerCase();
    const lowerQuery = query.toLowerCase();
    if (!lowerQuery || !lowerText.includes(lowerQuery)) {
      container.textContent = text;
      return;
    }
    const fragment = document.createDocumentFragment();
    let start = 0;
    let index = lowerText.indexOf(lowerQuery, 0);
    while (index !== -1) {
      if (index > start) fragment.appendChild(document.createTextNode(text.slice(start, index)));
      const mark = document.createElement('mark');
      mark.className = 'search-hit';
      mark.textContent = text.slice(index, index + lowerQuery.length);
      fragment.appendChild(mark);
      start = index + lowerQuery.length;
      index = lowerText.indexOf(lowerQuery, start);
    }
    if (start < text.length) fragment.appendChild(document.createTextNode(text.slice(start)));
    container.appendChild(fragment);
  }

  // ---------------------------------------------------------------------
  // 连续交互终端模型（适合 TTL 实时输出）
  // 合并连续 RX 数据流，处理 CR/LF、退格、Tab 与常见 ANSI 转义；
  // TX 以带来源标识的紧凑行穿插在时间顺序中。
  // ---------------------------------------------------------------------

  const MAX_TERM_ITEMS = 4000;
  const TERM_TAB_WIDTH = 8;

  function createTerminalModel() {
    return {
      items: [{ type: 'rx', text: '' }],
      cursor: 0,
      esc: null,
      csi: '',
      skipLF: false,
      cleared: false,
      afterTx: false,
    };
  }

  function trimTerminalItems(model) {
    const overflow = model.items.length - MAX_TERM_ITEMS;
    if (overflow > 0) model.items.splice(0, overflow);
  }

  function ensureTerminalLine(model) {
    let last = model.items[model.items.length - 1];
    if (!last || last.type !== 'rx') {
      last = { type: 'rx', text: '' };
      model.items.push(last);
      trimTerminalItems(model);
    }
    if (model.cursor > last.text.length) model.cursor = last.text.length;
    return last;
  }

  function terminalNewLine(model) {
    ensureTerminalLine(model);
    model.items.push({ type: 'rx', text: '' });
    model.cursor = 0;
    trimTerminalItems(model);
  }

  function writeTerminalChar(model, ch) {
    const line = ensureTerminalLine(model);
    if (model.cursor > line.text.length) {
      line.text += ' '.repeat(model.cursor - line.text.length);
    }
    line.text = line.text.slice(0, model.cursor) + ch + line.text.slice(model.cursor + 1);
    model.cursor += ch.length;
  }

  function parseFirstCsiParam(raw, fallback = 0) {
    const first = String(raw || '').split(';')[0].replace(/^[?>!]/, '');
    const value = parseInt(first, 10);
    return Number.isFinite(value) ? value : fallback;
  }

  function applyTerminalCsi(model, raw, final) {
    const p = parseFirstCsiParam(raw, 0);
    const count = p > 0 ? p : 1;
    if (final === 'K') {
      const line = ensureTerminalLine(model);
      if (p === 2) {
        line.text = '';
        model.cursor = 0;
      } else if (p === 1) {
        const end = Math.min(model.cursor, line.text.length);
        line.text = ' '.repeat(end) + line.text.slice(end);
      } else {
        const end = Math.min(model.cursor, line.text.length);
        line.text = line.text.slice(0, end);
        model.cursor = Math.min(model.cursor, line.text.length);
      }
      return;
    }
    if (final === 'J') {
      if (p === 2 || p === 3) {
        model.items = [{ type: 'rx', text: '' }];
        model.cursor = 0;
        model.cleared = true;
        return;
      }
      if (p === 0) {
        const line = ensureTerminalLine(model);
        const end = Math.min(model.cursor, line.text.length);
        line.text = line.text.slice(0, end);
        model.cursor = Math.min(model.cursor, line.text.length);
      }
      return;
    }
    if (final === 'G') {
      model.cursor = Math.max(0, p - 1);
      return;
    }
    if (final === 'D') {
      model.cursor = Math.max(0, model.cursor - count);
      return;
    }
    if (final === 'C') {
      const line = ensureTerminalLine(model);
      model.cursor = Math.min(line.text.length, model.cursor + count);
    }
  }

  function processTerminalRx(model, text) {
    const source = typeof text === 'string' ? text : '';
    for (const ch of source) {
      if (model.skipLF) {
        model.skipLF = false;
        if (ch === '\n') continue;
      }
      if (model.afterTx) {
        if (ch === '\r' || ch === '\n') {
          if (ch === '\r') model.skipLF = true;
          model.afterTx = false;
          continue;
        }
        model.afterTx = false;
      }
      // 轻量 ANSI 转义解析：忽略颜色 / 光标隐藏等，支持清理行与清屏
      if (model.esc === 'csi') {
        const code = ch.charCodeAt(0);
        if (code >= 0x40 && code <= 0x7e) {
          const raw = model.csi;
          model.csi = '';
          model.esc = null;
          applyTerminalCsi(model, raw, ch);
        } else if (model.csi.length < 48) {
          model.csi += ch;
        }
        continue;
      }
      if (model.esc === 'osc') {
        if (ch === '\x07') model.esc = null;
        else if (ch === '\x1b') model.esc = 'osc-esc';
        continue;
      }
      if (model.esc === 'osc-esc') {
        if (ch === '\\') model.esc = null;
        else if (ch !== '\x1b') model.esc = 'osc';
        continue;
      }
      if (model.esc === 'esc') {
        if (ch === '[') {
          model.esc = 'csi';
          model.csi = '';
        } else if (ch === ']') {
          model.esc = 'osc';
        } else {
          const code = ch.charCodeAt(0);
          model.esc = code >= 0x20 && code <= 0x2f ? 'esc-inter' : null;
        }
        continue;
      }
      if (model.esc === 'esc-inter') {
        const code = ch.charCodeAt(0);
        if (code >= 0x30 && code <= 0x7e) model.esc = null;
        else if (code < 0x20 || code > 0x2f) model.esc = null;
        continue;
      }
      if (ch === '\x1b') {
        model.esc = 'esc';
        continue;
      }

      if (ch === '\r') {
        // 串口终端的 CR / LF / CRLF 都按换行处理，适合行式 TTL 交互
        terminalNewLine(model);
        model.skipLF = true;
        continue;
      }
      if (ch === '\n') {
        terminalNewLine(model);
        continue;
      }
      if (ch === '\b') {
        const line = ensureTerminalLine(model);
        if (model.cursor > 0) {
          model.cursor -= 1;
          line.text = line.text.slice(0, model.cursor) + line.text.slice(model.cursor + 1);
        }
        continue;
      }
      if (ch === '\t') {
        ensureTerminalLine(model);
        const spaces = TERM_TAB_WIDTH - (model.cursor % TERM_TAB_WIDTH);
        for (let i = 0; i < spaces; i += 1) writeTerminalChar(model, ' ');
        continue;
      }
      const code = ch.charCodeAt(0);
      if (code < 0x20 || code === 0x7f) continue;
      writeTerminalChar(model, ch);
    }
  }

  function terminalTxPayload(event) {
    let text = displayText(event.text || '');
    text = text.replace(/\n+$/, '');
    return text || '(空)';
  }

  function processTerminalTx(model, event) {
    const last = model.items[model.items.length - 1];
    if (last && last.type === 'rx' && last.text === '') model.items.pop();
    model.items.push({
      type: 'tx',
      event,
      source: eventSourceLabel(event),
      text: terminalTxPayload(event),
    });
    model.cursor = 0;
    model.afterTx = true;
    trimTerminalItems(model);
  }

  function processTerminalEvent(model, event) {
    if (!event) return;
    if (event.direction === 'tx') {
      if (event.source === 'terminal') return;
      processTerminalTx(model, event);
    } else {
      processTerminalRx(model, event.text || '');
    }
  }

  function buildTerminalModel(events) {
    const model = createTerminalModel();
    (events || []).forEach((event) => processTerminalEvent(model, event));
    return model;
  }

  function buildTerminalElement(item) {
    if (item.type === 'tx') {
      const block = document.createElement('div');
      block.className = 'term-tx';
      if (item.event && typeof item.event.id === 'number') block.dataset.id = String(item.event.id);
      const tag = document.createElement('span');
      tag.className = 'term-tx-tag';
      tag.textContent = 'TX';
      block.appendChild(tag);
      if (item.source) {
        const source = document.createElement('span');
        source.className = 'term-tx-source';
        source.textContent = item.source;
        source.title = `发送来源：${item.source}`;
        block.appendChild(source);
      }
      const payload = document.createElement('span');
      payload.className = 'term-tx-payload';
      appendHighlighted(payload, item.text || '(空)', state.searchQuery.trim());
      block.appendChild(payload);
      return block;
    }
    const line = document.createElement('div');
    line.className = 'term-line';
    appendHighlighted(line, item.text || '', state.searchQuery.trim());
    return line;
  }

  function syncTerminalDom(oldItems, model) {
    const list = $('logList');
    const newItems = model.items;
    if (!oldItems.length) {
      renderTerminal();
      return;
    }
    if (newItems.length < oldItems.length && newItems.length === 0) {
      renderTerminal();
      return;
    }
    let trimmedFromFront = 0;
    if (newItems[0] !== oldItems[0]) {
      const index = oldItems.indexOf(newItems[0]);
      if (index === -1) {
        renderTerminal();
        return;
      }
      trimmedFromFront = index;
    }
    const survivingOldCount = oldItems.length - trimmedFromFront;
    if (newItems.length < survivingOldCount || survivingOldCount <= 0) {
      renderTerminal();
      return;
    }
    for (let i = 0; i < trimmedFromFront; i += 1) {
      if (list.firstElementChild) list.firstElementChild.remove();
    }
    // 原最后一行（通常是被追加/改写的当前行）可能在本次刷新中变化或被 TX 行替换
    const replaceIndex = survivingOldCount - 1;
    const oldElement = list.children[replaceIndex];
    const replacement = buildTerminalElement(newItems[replaceIndex]);
    if (oldElement) oldElement.replaceWith(replacement);
    else list.appendChild(replacement);
    if (survivingOldCount < newItems.length) {
      const fragment = document.createDocumentFragment();
      for (let i = survivingOldCount; i < newItems.length; i += 1) {
        fragment.appendChild(buildTerminalElement(newItems[i]));
      }
      list.appendChild(fragment);
    }
  }

  function buildRow(event) {
    const row = document.createElement('div');
    const direction = event.direction === 'tx' ? 'tx' : 'rx';
    row.className = `log-row ${direction}`;
    row.dataset.id = String(event.id);

    const time = document.createElement('span');
    time.className = 'log-time';
    time.textContent = formatTime(event.ts);

    const meta = document.createElement('span');
    meta.className = 'log-meta';

    const tag = document.createElement('span');
    tag.className = 'log-tag';
    tag.textContent = direction === 'tx' ? 'TX' : 'RX';
    meta.appendChild(tag);

    const source = eventSourceLabel(event);
    if (source) {
      const sourceChip = document.createElement('span');
      sourceChip.className = 'log-source';
      sourceChip.textContent = source;
      sourceChip.title = `发送来源：${source}`;
      meta.appendChild(sourceChip);
    }

    const payload = document.createElement('span');
    payload.className = 'log-payload';
    const display = state.viewMode === 'hex' ? (event.hex || '(空)') : displayText(event.text || '');
    appendHighlighted(payload, display, state.searchQuery.trim());

    row.append(time, meta, payload);
    return row;
  }

  function isTerminalAtBottom() {
    const terminal = $('terminal');
    return terminal.scrollHeight - terminal.scrollTop - terminal.clientHeight <= 12;
  }

  function scrollTerminalToBottom() {
    const terminal = $('terminal');
    terminal.scrollTop = terminal.scrollHeight;
  }

  function updateScrollBottomButton() {
    const button = $('scrollBottomBtn');
    const show = Boolean(state.autoScroll && !state.followBottom);
    button.hidden = !show;
    if (show) {
      $('scrollBottomText').textContent = state.newBelowCount > 0
        ? `回到底部 · ${state.newBelowCount} 条新数据`
        : '回到底部';
    }
  }

  function handleTerminalScroll() {
    const atBottom = isTerminalAtBottom();
    if (atBottom) {
      state.followBottom = true;
      state.newBelowCount = 0;
    } else if (state.autoScroll) {
      state.followBottom = false;
    }
    updateScrollBottomButton();
  }

  function jumpTerminalToBottom() {
    state.followBottom = true;
    state.newBelowCount = 0;
    scrollTerminalToBottom();
    updateScrollBottomButton();
  }

  function updateEmptyState(visibleCount) {
    const empty = $('terminalEmpty');
    const title = $('emptyTitle');
    const desc = $('emptyDesc');
    if (state.events.length === 0) {
      const connected = Boolean(state.status && state.status.connected);
      empty.hidden = false;
      title.textContent = connected ? EMPTY_CONNECTED_TITLE : EMPTY_DISCONNECTED_TITLE;
      desc.innerHTML = connected ? EMPTY_CONNECTED_DESC_HTML : EMPTY_DISCONNECTED_DESC_HTML;
    } else if (visibleCount === 0) {
      empty.hidden = false;
      title.textContent = '没有匹配的记录';
      desc.textContent = '尝试调整搜索关键词或切换 RX / TX 方向筛选。';
    } else {
      empty.hidden = true;
    }
  }

  function updateFilterCount(visibleCount) {
    const filterActive = isFilterActive();
    let total = visibleCount;
    if (filterActive) {
      total = 0;
      for (const event of state.events) {
        if (isRenderableEvent(event)) total += 1;
      }
    }
    $('filterCount').textContent = filterActive
      ? `显示 ${visibleCount} / ${total} 条`
      : `共 ${total} 条`;
  }

  function renderTerminal() {
    const list = $('logList');
    state.renderQueue = [];
    state.filterCountDirty = false;
    const visible = state.events.filter(shouldRenderEvent);
    list.textContent = '';
    list.dataset.view = state.viewMode;
    const fragment = document.createDocumentFragment();
    if (state.viewMode === 'terminal') {
      state.term = buildTerminalModel(visible);
      for (const item of state.term.items) fragment.appendChild(buildTerminalElement(item));
    } else {
      for (const event of visible) fragment.appendChild(buildRow(event));
    }
    list.appendChild(fragment);
    updateEmptyState(visible.length);
    updateFilterCount(visible.length);
    if (state.autoScroll && state.followBottom && !state.paused) scrollTerminalToBottom();
    updatePauseBanner();
    updateScrollBottomButton();
  }

  function flushRenderQueue() {
    if (state.paused || state.renderQueue.length === 0) {
      state.renderQueue = [];
      if (state.filterCountDirty) {
        state.filterCountDirty = false;
        updateFilterCount(countVisibleEvents());
      }
      return;
    }
    if (state.renderQueue.length > RENDER_REBUILD_THRESHOLD) {
      renderTerminal();
      return;
    }

    const queued = state.renderQueue;
    state.renderQueue = [];
    const list = $('logList');
    list.dataset.view = state.viewMode;
    let appended = 0;

    if (state.viewMode === 'terminal') {
      if (!state.term) state.term = createTerminalModel();
      const oldItems = state.term.items.slice();
      state.term.cleared = false;
      for (const event of queued) {
        if (!shouldRenderEvent(event)) continue;
        processTerminalEvent(state.term, event);
        appended += 1;
      }
      if (appended > 0) {
        if (state.term.cleared) renderTerminal();
        else syncTerminalDom(oldItems, state.term);
      }
    } else {
      const fragment = document.createDocumentFragment();
      for (const event of queued) {
        if (!shouldRenderEvent(event)) continue;
        fragment.appendChild(buildRow(event));
        appended += 1;
      }
      if (appended > 0) {
        list.appendChild(fragment);
        const oldestActiveId = state.events.length ? state.events[0].id : 0;
        while (list.firstElementChild && Number(list.firstElementChild.dataset.id) < oldestActiveId) {
          list.firstElementChild.remove();
        }
        while (list.children.length > MAX_EVENTS) list.firstElementChild.remove();
      }
    }

    state.filterCountDirty = false;
    const visibleCount = countVisibleEvents();
    updateEmptyState(visibleCount);
    updateFilterCount(visibleCount);
    if (appended > 0) {
      if (state.autoScroll && state.followBottom) {
        scrollTerminalToBottom();
      } else if (state.autoScroll) {
        state.newBelowCount += appended;
        updateScrollBottomButton();
      }
    }
  }

  function scheduleRenderFlush() {
    if (state.renderScheduled) return;
    state.renderScheduled = true;
    const raf = window.requestAnimationFrame
      ? window.requestAnimationFrame.bind(window)
      : (callback) => setTimeout(callback, 16);
    raf(() => {
      state.renderScheduled = false;
      flushRenderQueue();
    });
  }

  function handleDataEvent(event) {
    if (typeof event.id !== 'number' || !Number.isFinite(event.id)) return;
    if (event.id <= state.clearedUpToId) return;

    // RX 由读线程发布、TX 由写线程发布，极小概率出现 ID 略小的后到事件：
    // 不能直接丢弃，否则终端会少一条记录；已存在则忽略，否则按 ID 插回并整屏重绘
    if (event.id <= state.lastEventId) {
      if (state.events.some((item) => item.id === event.id)) return;
      flashEventDirection(event);
      state.events.push(event);
      state.events.sort((a, b) => a.id - b.id);
      if (state.events.length > MAX_EVENTS) {
        state.events.splice(0, state.events.length - MAX_EVENTS);
      }
      if (state.paused) {
        state.pendingCount += 1;
        updatePauseBanner();
      } else {
        renderTerminal();
      }
      scheduleStatusRefresh();
      return;
    }

    flashEventDirection(event);
    state.lastEventId = event.id;
    state.events.push(event);
    if (state.events.length > MAX_EVENTS) {
      state.events.splice(0, state.events.length - MAX_EVENTS);
    }

    if (state.paused) {
      state.pendingCount += 1;
      updatePauseBanner();
    } else {
      if (shouldRenderEvent(event)) state.renderQueue.push(event);
      else state.filterCountDirty = true;
      if (state.renderQueue.length > MAX_EVENTS) {
        state.renderQueue.splice(0, state.renderQueue.length - MAX_EVENTS);
      }
      scheduleRenderFlush();
    }
    scheduleStatusRefresh();
  }

  function updatePauseBanner() {
    const banner = $('pausedBanner');
    banner.hidden = !state.paused;
    if (!state.paused) return;
    $('pausedText').textContent = state.pendingCount > 0
      ? `已暂停显示 · ${state.pendingCount} 条新数据`
      : '已暂停显示 · 暂未收到新数据';
  }

  function setPaused(paused) {
    if (state.paused === paused) return;
    if (paused) {
      // 尚未刷新到 DOM 的排队事件也计入“暂停期间新数据”
      state.pendingCount += state.renderQueue.length;
      state.renderQueue = [];
    }
    state.paused = paused;
    const button = $('pauseBtn');
    button.setAttribute('aria-pressed', String(paused));
    button.classList.toggle('is-active', paused);
    $('pauseBtnText').textContent = paused ? '继续' : '暂停';
    $('pauseIconUse').setAttribute('href', paused ? '#i-play' : '#i-pause');
    if (paused) {
      updatePauseBanner();
      updateScrollBottomButton();
    } else {
      state.pendingCount = 0;
      if (state.autoScroll) {
        state.followBottom = true;
        state.newBelowCount = 0;
      }
      renderTerminal();
    }
  }

  function syncViewModeControls() {
    const modes = [
      ['viewTerminalBtn', 'terminal'],
      ['viewLogBtn', 'log'],
      ['viewHexBtn', 'hex'],
    ];
    modes.forEach(([id, mode]) => {
      const button = $(id);
      if (!button) return;
      const active = state.viewMode === mode;
      button.classList.toggle('is-active', active);
      button.setAttribute('aria-pressed', String(active));
    });
    const terminalMode = state.viewMode === 'terminal';
    const timestampButton = $('timestampToggle');
    timestampButton.disabled = terminalMode;
    timestampButton.title = terminalMode
      ? '终端模式为连续流输出，不逐条显示时间戳（切换到日志或 HEX 可用）'
      : '显示或隐藏时间戳';
    $('terminal').classList.toggle('hide-time', !state.showTimestamp && !terminalMode);
    $('logList').dataset.view = state.viewMode;
  }

  function setViewMode(mode) {
    const next = mode === 'hex' ? 'hex' : (mode === 'log' ? 'log' : 'terminal');
    if (state.paused) setPaused(false);
    state.viewMode = next;
    safeSet(localStorage, KEYS.view, next);
    syncViewModeControls();
    renderTerminal();
  }

  function setShowTimestamp(value) {
    state.showTimestamp = Boolean(value);
    safeSet(localStorage, KEYS.timestamps, state.showTimestamp ? '1' : '0');
    $('timestampToggle').classList.toggle('is-active', state.showTimestamp);
    $('timestampToggle').setAttribute('aria-pressed', String(state.showTimestamp));
    if (state.viewMode !== 'terminal') {
      $('terminal').classList.toggle('hide-time', !state.showTimestamp);
    }
  }

  function setAutoScroll(value) {
    state.autoScroll = Boolean(value);
    safeSet(localStorage, KEYS.autoscroll, state.autoScroll ? '1' : '0');
    $('autoscrollToggle').classList.toggle('is-active', state.autoScroll);
    $('autoscrollToggle').setAttribute('aria-pressed', String(state.autoScroll));
    if (state.autoScroll) {
      state.followBottom = true;
      state.newBelowCount = 0;
      if (!state.paused) scrollTerminalToBottom();
    } else {
      state.newBelowCount = 0;
    }
    updateScrollBottomButton();
  }

  function clearTerminalLocal(upToId) {
    state.clearedUpToId = Math.max(
      state.clearedUpToId || 0,
      state.lastEventId || 0,
      Number(upToId) || 0,
    );
    state.events = [];
    state.renderQueue = [];
    state.pendingCount = 0;
    state.newBelowCount = 0;
    state.filterCountDirty = false;
    state.followBottom = true;
    state.term = createTerminalModel();
    $('logList').textContent = '';
    $('terminal').scrollTop = 0;
    updateEmptyState(0);
    updateFilterCount(0);
    updatePauseBanner();
    updateScrollBottomButton();
  }

  async function clearTerminal() {
    if (!state.ready) {
      clearTerminalLocal();
      return;
    }
    try {
      const result = await api('/api/serial/history/clear', { method: 'POST' });
      clearTerminalLocal(result && result.last_id);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) return;
      showToast(err.message || '清空服务端历史失败', 'error');
    }
  }

  function applyFilterChange() {
    if (state.autoScroll) {
      state.followBottom = true;
      state.newBelowCount = 0;
    }
    renderTerminal();
  }

  function setDirectionFilter(direction) {
    const next = ['all', 'rx', 'tx'].includes(direction) ? direction : 'all';
    if (state.directionFilter === next) return;
    state.directionFilter = next;
    document.querySelectorAll('#directionFilter .seg-btn').forEach((button) => {
      const active = button.dataset.direction === next;
      button.classList.toggle('is-active', active);
      button.setAttribute('aria-pressed', String(active));
    });
    applyFilterChange();
  }

  function setSearchQuery(query, options = {}) {
    state.searchQuery = typeof query === 'string' ? query : '';
    $('searchClearBtn').hidden = state.searchQuery.length === 0;
    if (options.render !== false) applyFilterChange();
  }

  function handleSearchInput() {
    const value = $('searchInput').value;
    state.searchQuery = value;
    $('searchClearBtn').hidden = value.length === 0;
    clearTimeout(state.searchDebounceTimer);
    state.searchDebounceTimer = setTimeout(() => applyFilterChange(), 100);
  }

  function clearSearch() {
    $('searchInput').value = '';
    clearTimeout(state.searchDebounceTimer);
    setSearchQuery('');
    $('searchInput').focus();
  }

  function visibleEventsForOutput() {
    return state.events.filter(shouldRenderEvent);
  }

  function buildTerminalText(events) {
    const model = buildTerminalModel(events);
    return model.items.map((item) => {
      if (item.type === 'tx') {
        const source = item.source ? ` · ${item.source}` : '';
        return `[TX${source}] ${item.text || ''}`;
      }
      return item.text || '';
    }).join('\n');
  }

  function buildLogText(includeHeader, events) {
    const sourceEvents = events || visibleEventsForOutput();
    const lines = [];
    const filterNote = [
      state.directionFilter !== 'all' ? `方向=${state.directionFilter.toUpperCase()}` : '',
      state.searchQuery.trim() ? `关键词=${state.searchQuery.trim()}` : '',
    ].filter(Boolean).join('；');
    if (includeHeader) {
      const port = (state.status && state.status.port) || 'serial';
      lines.push('# 串口 MCP 收发日志');
      lines.push(`# 端口: ${port}`);
      lines.push(`# 导出时间: ${formatDateTime(Date.now() / 1000)}`);
      const modeLabel = state.viewMode === 'hex' ? 'HEX' : (state.viewMode === 'log' ? '文本日志' : '交互终端');
      lines.push(`# 显示格式: ${modeLabel}`);
      if (filterNote) lines.push(`# 筛选: ${filterNote}`);
      lines.push('');
    }
    if (state.viewMode === 'terminal') {
      const header = lines.length ? `${lines.join('\n')}\n` : '';
      const body = buildTerminalText(sourceEvents);
      return `${header}${body}${body && !body.endsWith('\n') ? '\n' : ''}`;
    }
    sourceEvents.forEach((event) => {
      const time = formatDateTime(event.ts);
      const direction = event.direction === 'tx' ? 'TX' : 'RX';
      const source = eventSourceLabel(event);
      const label = source ? `${direction}:${source}` : direction;
      const body = state.viewMode === 'hex' ? (event.hex || '') : displayText(event.text || '');
      lines.push(`${time} [${label}] ${body}`);
    });
    return lines.join('\n') + (sourceEvents.length ? '\n' : '');
  }

  async function copyTerminal() {
    const events = visibleEventsForOutput();
    if (!events.length) {
      showToast(state.events.length ? '当前筛选结果为空，没有可复制内容' : '终端暂无内容可复制', 'info');
      return;
    }
    const text = buildLogText(false, events);
    const ok = await copyText(text);
    if (ok) showToast(isFilterActive() ? `已复制筛选结果（${events.length} 条）` : '已复制终端内容', 'success');
    else showCopyFallback(text);
  }

  function exportLog() {
    const events = visibleEventsForOutput();
    if (!events.length) {
      showToast(state.events.length ? '当前筛选结果为空，没有可导出内容' : '终端暂无内容可导出', 'info');
      return;
    }
    const blob = new Blob([buildLogText(true, events)], { type: 'text/plain;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement('a');
    const port = ((state.status && state.status.port) || 'serial').replace(/[^\w.-]+/g, '_');
    anchor.href = url;
    anchor.download = `serial-${port}-${formatFileStamp()}.txt`;
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1200);
    showToast(isFilterActive() ? `已导出筛选结果（${events.length} 条）` : '日志已导出', 'success');
  }

  // ---------------------------------------------------------------------
  // 发送区与快捷指令
  // ---------------------------------------------------------------------

  function getComposerValidation() {
    const raw = $('sendInput').value;
    const ending = $('lineEndingSelect').value || 'none';
    const suffix = ENDING_BYTES[ending] ?? 0;
    if (state.sendFormat === 'hex') {
      const parsed = parseHexInput(raw);
      if (!parsed.ok) return { ok: false, empty: false, bytes: 0, error: parsed.error };
      const bytes = parsed.bytes > 0 ? parsed.bytes + suffix : 0;
      return { ok: bytes > 0, empty: bytes === 0, bytes, error: bytes === 0 ? '发送内容为空' : '' };
    }
    const rawBytes = new TextEncoder().encode(raw).length;
    const bytes = rawBytes > 0 ? rawBytes + suffix : 0;
    return { ok: bytes > 0, empty: bytes === 0, bytes, error: '' };
  }

  function updateComposerPreview() {
    const validation = getComposerValidation();
    const preview = $('bytePreview');
    const invalid = !validation.ok && !validation.empty;
    preview.classList.toggle('is-invalid', invalid);
    if (validation.empty) preview.textContent = '0 B';
    else if (invalid) preview.textContent = 'HEX 格式有误';
    else preview.textContent = `${validation.bytes} B`;

    const connected = Boolean(state.status && state.status.connected);
    $('sendBtn').disabled = !(connected && validation.ok && !state.sending);
    $('sendBtnText').textContent = state.sending ? '发送中…' : '发送';
  }

  function autoGrowInput() {
    const input = $('sendInput');
    input.style.height = 'auto';
    const height = Math.min(150, Math.max(50, input.scrollHeight));
    input.style.height = `${height}px`;
    input.style.overflowY = input.scrollHeight > 150 ? 'auto' : 'hidden';
  }

  function setComposerOpen(open, options = {}) {
    const box = $('composerBox');
    const button = $('composerToggleBtn');
    if (!box || !button) return;
    const next = Boolean(open);
    box.hidden = !next;
    button.setAttribute('aria-expanded', String(next));
    $('composerToggleText').textContent = next ? '收起发送' : '高级发送';
    if (next) {
      updateComposerPreview();
      autoGrowInput();
      if (options.focus !== false) $('sendInput').focus();
    }
  }

  // ---------------------------------------------------------------------
  // 终端直接键盘输入：点击终端后按键实时发送（TTL 交互式终端）
  // ---------------------------------------------------------------------

  function clearTerminalInputTimer() {
    if (terminalInputTimer) {
      clearTimeout(terminalInputTimer);
      terminalInputTimer = null;
    }
  }

  function resetTerminalInputQueue() {
    clearTerminalInputTimer();
    terminalInputBuffer = [];
    terminalInputUrgent = false;
  }

  function terminalInputBytes(text) {
    return Array.from(terminalTextEncoder.encode(String(text)));
  }

  function terminalBytesToHex(bytes) {
    return bytes.map((value) => value.toString(16).padStart(2, '0')).join(' ');
  }

  function scheduleTerminalInputFlush() {
    if (terminalInputTimer || terminalInputSending) return;
    terminalInputTimer = setTimeout(() => {
      terminalInputTimer = null;
      flushTerminalInput();
    }, TERMINAL_INPUT_BATCH_MS);
  }

  async function flushTerminalInput() {
    clearTerminalInputTimer();
    if (terminalInputSending) {
      terminalInputUrgent = true;
      return;
    }
    if (terminalInputBuffer.length === 0) return;
    terminalInputSending = true;
    terminalInputUrgent = false;
    try {
      while (terminalInputBuffer.length > 0) {
        const chunk = terminalInputBuffer.splice(0, TERMINAL_INPUT_CHUNK_BYTES);
        await api('/api/serial/write', {
          method: 'POST',
          body: {
            data: terminalBytesToHex(chunk),
            format: 'hex',
            line_ending: 'none',
            source: 'terminal',
          },
        });
        scheduleStatusRefresh();
      }
    } catch (err) {
      terminalInputBuffer = [];
      terminalInputUrgent = false;
      if (!(err instanceof ApiError && err.status === 401)) {
        showToast(err.message || '终端输入发送失败', 'error');
      }
    } finally {
      terminalInputSending = false;
      if (terminalInputBuffer.length > 0) {
        if (terminalInputUrgent) flushTerminalInput();
        else scheduleTerminalInputFlush();
      }
    }
  }

  function queueTerminalBytes(bytes, options = {}) {
    if (!bytes || bytes.length === 0) return;
    for (const byte of bytes) terminalInputBuffer.push(byte);
    const urgent = Boolean(options.urgent) || terminalInputBuffer.length >= TERMINAL_INPUT_CHUNK_BYTES;
    if (urgent) {
      terminalInputUrgent = true;
      flushTerminalInput();
    } else {
      scheduleTerminalInputFlush();
    }
  }

  function sendTerminalText(text, options = {}) {
    if (!text) return;
    queueTerminalBytes(terminalInputBytes(text), options);
  }

  function isTerminalInputConnected() {
    return Boolean(state.status && state.status.connected);
  }

  function terminalHasSelection() {
    if (!window.getSelection) return false;
    const selection = window.getSelection();
    return Boolean(selection && selection.toString());
  }

  function focusTerminalForInput(event) {
    const target = event.target;
    if (target instanceof HTMLElement && target.closest('button, a, input, select, textarea')) return;
    const terminal = $('terminal');
    if (document.activeElement !== terminal) terminal.focus({ preventScroll: true });
  }

  function handleTerminalKeydown(event) {
    if (!isTerminalInputConnected()) return;
    const target = event.target;
    if (target instanceof HTMLElement && target.closest('button, a, input, select, textarea')) return;
    if (event.isComposing || terminalComposing || event.key === 'Process' || event.key === 'Dead') return;

    if (event.ctrlKey || event.metaKey) {
      const key = event.key.toLowerCase();
      // Ctrl+V 交给 paste 事件；有选中文本时保留复制快捷键
      if (key === 'v') return;
      if ((key === 'c' || key === 'x') && terminalHasSelection()) return;
      if (/^[a-z]$/.test(key)) {
        event.preventDefault();
        queueTerminalBytes([key.charCodeAt(0) - 96], { urgent: true });
      }
      return;
    }

    if (event.altKey) {
      if (event.key.length === 1) {
        event.preventDefault();
        queueTerminalBytes([0x1b, ...terminalInputBytes(event.key)], { urgent: true });
      }
      return;
    }

    let sequence = TERMINAL_KEY_SEQUENCES[event.key];
    if (event.key === 'Tab' && event.shiftKey) sequence = '\x1b[Z';
    if (sequence) {
      event.preventDefault();
      queueTerminalBytes(terminalInputBytes(sequence), { urgent: true });
      return;
    }

    if (event.key.length === 1) {
      event.preventDefault();
      queueTerminalBytes(terminalInputBytes(event.key));
    }
  }

  function handleTerminalPaste(event) {
    if (!isTerminalInputConnected()) return;
    const target = event.target;
    if (target instanceof HTMLElement && target.closest('button, a, input, select, textarea')) return;
    const text = event.clipboardData ? event.clipboardData.getData('text/plain') : '';
    if (!text) return;
    event.preventDefault();
    // 粘贴多行文本时统一为 CR，与终端 Enter 键保持一致
    sendTerminalText(text.replace(/\r?\n/g, '\r'), { urgent: true });
  }

  function handleTerminalCompositionStart() {
    terminalComposing = true;
  }

  function handleTerminalCompositionEnd(event) {
    terminalComposing = false;
    if (!isTerminalInputConnected()) return;
    if (event.data) sendTerminalText(event.data);
  }

  function setSendFormat(format, options = {}) {
    state.sendFormat = format === 'hex' ? 'hex' : 'text';
    if (options.persist !== false) safeSet(localStorage, KEYS.sendFormat, state.sendFormat);
    const isHex = state.sendFormat === 'hex';
    $('formatTextBtn').classList.toggle('is-active', !isHex);
    $('formatTextBtn').setAttribute('aria-pressed', String(!isHex));
    $('formatHexBtn').classList.toggle('is-active', isHex);
    $('formatHexBtn').setAttribute('aria-pressed', String(isHex));
    $('sendInput').placeholder = isHex
      ? '输入十六进制字节，如 01 03 00 00 00 0A C5 CD（Enter 发送，Shift + Enter 换行）'
      : '输入要发送的文本，Enter 发送，Shift + Enter 换行，Ctrl + ↑ / ↓ 浏览历史';
    updateComposerPreview();
  }

  function handleLineEndingChange() {
    const value = $('lineEndingSelect').value;
    state.lineEnding = SEND_ENDINGS.includes(value) ? value : 'none';
    safeSet(localStorage, KEYS.lineEnding, state.lineEnding);
    updateComposerPreview();
  }

  function pushHistory(text) {
    if (!text) {
      state.historyIndex = -1;
      return;
    }
    if (state.history[state.history.length - 1] !== text) {
      state.history.push(text);
      if (state.history.length > HISTORY_LIMIT) state.history.shift();
      saveSendHistory();
    }
    state.historyIndex = -1;
    state.historyDraft = '';
  }

  function setCaretToEnd(input) {
    try {
      input.setSelectionRange(input.value.length, input.value.length);
    } catch (_) {
      /* ignore */
    }
  }

  function navigateHistory(direction) {
    if (!state.history.length) return;
    if (state.historyIndex === -1) {
      state.historyDraft = $('sendInput').value;
      state.historyIndex = state.history.length;
    }
    let next = state.historyIndex + direction;
    if (next < 0) next = 0;
    if (next >= state.history.length) {
      state.historyIndex = -1;
      $('sendInput').value = state.historyDraft || '';
    } else {
      state.historyIndex = next;
      $('sendInput').value = state.history[state.historyIndex];
    }
    setCaretToEnd($('sendInput'));
    updateComposerPreview();
    autoGrowInput();
  }

  function handleComposerKeydown(event) {
    // Enter 发送（兼容 Ctrl/⌘ + Enter）；Shift + Enter 换行；输入法组合态下的 Enter 交给输入法处理
    const composing = event.isComposing || event.keyCode === 229;
    if (event.key === 'Enter' && !event.shiftKey && !composing) {
      event.preventDefault();
      sendCurrent();
      return;
    }
    if (event.ctrlKey && event.key === 'ArrowUp') {
      event.preventDefault();
      navigateHistory(-1);
      return;
    }
    if (event.ctrlKey && event.key === 'ArrowDown') {
      event.preventDefault();
      navigateHistory(1);
    }
  }

  async function writeSerial(data, format, lineEnding, source = 'web') {
    return api('/api/serial/write', {
      method: 'POST',
      body: { data, format, line_ending: lineEnding, source },
    });
  }

  async function sendCurrent() {
    if (state.sending) return;
    if (!state.status || !state.status.connected) {
      showToast('请先连接串口，再发送数据', 'info');
      return;
    }
    const validation = getComposerValidation();
    if (!validation.ok) {
      showToast(validation.error || '发送内容无效', 'error');
      return;
    }
    const data = $('sendInput').value;
    const format = state.sendFormat;
    const lineEnding = $('lineEndingSelect').value;
    state.sending = true;
    updateComposerPreview();
    try {
      await writeSerial(data, format, lineEnding, 'web');
      pushHistory(data);
      $('sendInput').value = '';
      state.historyIndex = -1;
      state.historyDraft = '';
      scheduleStatusRefresh();
    } catch (err) {
      showToast(err.message || '发送失败', 'error', 5200);
      if (err.status === 409) await refreshStatusQuiet();
    } finally {
      state.sending = false;
      updateComposerPreview();
      autoGrowInput();
      if (state.status && state.status.connected) $('sendInput').focus();
    }
  }

  const QUICK_ENDING_LABELS = {
    none: '不追加结尾',
    lf: 'LF 换行 (\\n)',
    crlf: 'CRLF 回车换行 (\\r\\n)',
    cr: 'CR 回车 (\\r)',
  };

  function quickPeriodSummary(command) {
    const interval = Number(command.intervalMs) > 0 ? Math.round(command.intervalMs) : 0;
    if (!interval) return '单次指令';
    const count = Number(command.count) > 0 ? Math.round(command.count) : 0;
    return `${interval} ms / ${count > 0 ? `共 ${count} 次` : '一直发送'}`;
  }

  function quickCommandTitle(command) {
    const formatLabel = command.format === 'hex' ? 'HEX' : '文本';
    const endingLabel = QUICK_ENDING_LABELS[command.lineEnding] || QUICK_ENDING_LABELS.none;
    const shown = command.label || command.text;
    return `点击发送：${shown}（${formatLabel} · ${endingLabel}；周期：${quickPeriodSummary(command)}）`;
  }

  function hexToBytes(text) {
    const cleaned = String(text || '').replace(/0x|\\x/gi, '').replace(/[\s,;:_-]+/g, '');
    if (!cleaned) return new Uint8Array(0);
    if (!/^[0-9a-fA-F]+$/.test(cleaned) || cleaned.length % 2 !== 0) return null;
    const bytes = new Uint8Array(cleaned.length / 2);
    for (let index = 0; index < bytes.length; index += 1) {
      bytes[index] = parseInt(cleaned.slice(index * 2, index * 2 + 2), 16);
    }
    return bytes;
  }

  function bytesToHexSpaced(bytes) {
    return Array.from(bytes, (value) => value.toString(16).padStart(2, '0')).join(' ').toUpperCase();
  }

  function bytesToBase64(bytes) {
    let binary = '';
    for (const byte of bytes) binary += String.fromCharCode(byte);
    return btoa(binary);
  }

  function bytesToDisplayText(bytes) {
    const decoder = new TextDecoder('utf-8', { fatal: true });
    let out = '';
    let index = 0;
    while (index < bytes.length) {
      const byte = bytes[index];
      if (byte === 0x5c) {
        out += '\\\\';
        index += 1;
        continue;
      }
      if (byte === 0x0d) {
        out += '\\r';
        index += 1;
        continue;
      }
      if (byte === 0x0a) {
        out += '\\n';
        index += 1;
        continue;
      }
      if (byte === 0x09) {
        out += '\\t';
        index += 1;
        continue;
      }
      if (byte >= 0x20 && byte <= 0x7e) {
        out += String.fromCharCode(byte);
        index += 1;
        continue;
      }
      if (byte < 0x20 || byte === 0x7f) {
        out += `\\x${byte.toString(16).padStart(2, '0')}`;
        index += 1;
        continue;
      }
      const expected = byte >= 0xf0 ? 4 : (byte >= 0xe0 ? 3 : (byte >= 0xc0 ? 2 : 0));
      let decoded = null;
      if (expected > 0 && index + expected <= bytes.length) {
        try {
          decoded = decoder.decode(bytes.slice(index, index + expected));
        } catch (_) {
          decoded = null;
        }
      }
      if (decoded !== null) {
        out += decoded;
        index += expected;
      } else {
        out += `\\x${byte.toString(16).padStart(2, '0')}`;
        index += 1;
      }
    }
    return out;
  }

  function decodeQuickTextEscapes(text) {
    const source = String(text || '');
    const encoder = new TextEncoder();
    const bytes = [];
    let plain = '';
    const flush = () => {
      if (!plain) return;
      for (const byte of encoder.encode(plain)) bytes.push(byte);
      plain = '';
    };
    for (let index = 0; index < source.length; index += 1) {
      const char = source[index];
      if (char !== '\\') {
        plain += char;
        continue;
      }
      const next = source[index + 1];
      if (next === '\\') {
        flush();
        bytes.push(0x5c);
        index += 1;
      } else if (next === 'r') {
        flush();
        bytes.push(0x0d);
        index += 1;
      } else if (next === 'n') {
        flush();
        bytes.push(0x0a);
        index += 1;
      } else if (next === 't') {
        flush();
        bytes.push(0x09);
        index += 1;
      } else if (next === 'x' && /^[0-9a-fA-F]{2}$/.test(source.slice(index + 2, index + 4))) {
        flush();
        bytes.push(parseInt(source.slice(index + 2, index + 4), 16));
        index += 3;
      } else {
        plain += char;
      }
    }
    flush();
    return new Uint8Array(bytes);
  }

  function quickCommandRequest(command, lineEnding) {
    if (command.format === 'hex') {
      return { data: command.text, format: 'hex', lineEnding };
    }
    if (command.escaped) {
      const bytes = decodeQuickTextEscapes(command.text);
      return { data: bytesToBase64(bytes), format: 'base64', lineEnding };
    }
    return { data: command.text, format: 'text', lineEnding };
  }

  const QUICK_LINE_ENDING_BYTES = {
    none: [],
    lf: [0x0a],
    crlf: [0x0d, 0x0a],
    cr: [0x0d],
  };
  const QUICK_TOOLTIP_DELAY = 260;
  let quickTooltipTimer = 0;
  let quickTooltipPendingChip = null;
  let quickTooltipChip = null;

  function quickCommandBodyBytes(command) {
    if (command.format === 'hex') return hexToBytes(command.text);
    if (command.escaped) return decodeQuickTextEscapes(command.text);
    return new TextEncoder().encode(command.text);
  }

  function quickCommandEndingInfo(command) {
    let value = command.lineEnding;
    if (value === 'inherit' || !Object.prototype.hasOwnProperty.call(QUICK_LINE_ENDING_BYTES, value)) {
      value = 'none';
    }
    return { value, inherited: false };
  }

  function quickCommandInspect(command) {
    const ending = quickCommandEndingInfo(command);
    const body = quickCommandBodyBytes(command);
    if (!body) {
      return {
        valid: false,
        body: new Uint8Array(0),
        full: new Uint8Array(0),
        hex: '',
        text: '',
        ending,
      };
    }
    const suffix = QUICK_LINE_ENDING_BYTES[ending.value] || [];
    const full = new Uint8Array(body.length + suffix.length);
    full.set(body, 0);
    full.set(suffix, body.length);
    return {
      valid: true,
      body,
      full,
      ending,
      hex: bytesToHexSpaced(full),
      text: bytesToDisplayText(full),
    };
  }

  function quickEndingDetail(command) {
    const ending = quickCommandEndingInfo(command);
    return QUICK_ENDING_LABELS[ending.value] || QUICK_ENDING_LABELS.none;
  }

  function quickChipIndex(chip) {
    const send = chip.querySelector('[data-quick-send]');
    if (!send) return -1;
    const index = Number(send.dataset.quickSend);
    return Number.isInteger(index) ? index : -1;
  }

  function appendQuickTooltipBlock(tip, label, meta, value) {
    const block = document.createElement('div');
    block.className = 'quick-tooltip-block';
    const head = document.createElement('div');
    head.className = 'quick-tooltip-label';
    const title = document.createElement('span');
    title.textContent = label;
    head.appendChild(title);
    if (meta) {
      const right = document.createElement('span');
      right.textContent = meta;
      head.appendChild(right);
    }
    const code = document.createElement('code');
    code.className = 'quick-tooltip-code';
    code.textContent = value;
    block.append(head, code);
    tip.appendChild(block);
  }

  function appendQuickTooltipMeta(grid, label, value) {
    const item = document.createElement('div');
    item.className = 'quick-tooltip-meta-item';
    const key = document.createElement('span');
    key.className = 'quick-tooltip-key';
    key.textContent = `${label}：`;
    const val = document.createElement('span');
    val.className = 'quick-tooltip-value';
    val.textContent = value;
    item.append(key, val);
    grid.appendChild(item);
  }

  function renderQuickTooltip(tip, command, index) {
    tip.textContent = '';
    const inspected = quickCommandInspect(command);
    const formatLabel = command.format === 'hex' ? 'HEX' : '文本';
    const runningHere = Boolean(state.periodic.running && state.periodicIndex === index);

    const head = document.createElement('div');
    head.className = 'quick-tooltip-head';
    const title = document.createElement('span');
    title.className = 'quick-tooltip-title';
    title.textContent = command.label || command.text || '快捷指令';
    title.title = command.label || command.text || '';
    const tags = document.createElement('span');
    tags.className = 'quick-tooltip-tags';
    const formatTag = document.createElement('span');
    formatTag.className = 'quick-tooltip-tag is-format';
    formatTag.textContent = formatLabel;
    tags.appendChild(formatTag);
    if (runningHere) {
      const runningTag = document.createElement('span');
      runningTag.className = 'quick-tooltip-tag is-running';
      runningTag.textContent = '周期运行中';
      tags.appendChild(runningTag);
    }
    head.append(title, tags);
    tip.appendChild(head);

    const appendHexBlock = () => appendQuickTooltipBlock(
      tip,
      'HEX 字节',
      `${inspected.full.length} 字节`,
      inspected.valid ? (inspected.hex || '（空）') : 'HEX 格式有误，请编辑修正',
    );
    const appendTextBlock = () => appendQuickTooltipBlock(
      tip,
      '文本显示',
      '',
      inspected.valid ? (inspected.text || '（空）') : 'HEX 格式有误',
    );
    // 按指令自身格式优先展示：文本指令先文本后 HEX；HEX 指令先 HEX 后转义文本
    if (command.format === 'hex') {
      appendHexBlock();
      appendTextBlock();
    } else {
      appendTextBlock();
      appendHexBlock();
    }

    const meta = document.createElement('div');
    meta.className = 'quick-tooltip-meta';
    appendQuickTooltipMeta(meta, '格式', formatLabel);
    appendQuickTooltipMeta(meta, '每次发送', `${inspected.full.length} 字节`);
    appendQuickTooltipMeta(meta, '结尾', quickEndingDetail(command));
    appendQuickTooltipMeta(
      meta,
      '周期',
      quickPeriodSummary(command),
    );
    tip.appendChild(meta);

    const foot = document.createElement('div');
    foot.className = 'quick-tooltip-foot';
    if (runningHere) {
      const sent = Number(state.periodic.sent) || 0;
      const limit = Number(state.periodic.limit) || Number(command.count) || 0;
      foot.textContent = `周期发送中 · 已发送 ${sent}${limit > 0 ? `/${limit}` : ''} 次 · 点击时钟按钮停止`;
    } else if (!(Number(command.intervalMs) > 0)) {
      foot.textContent = '单次指令 · 点击指令发送 1 次';
    } else {
      foot.textContent = '点击指令发送 1 次 · 点击时钟按钮启动周期发送';
    }
    tip.appendChild(foot);
  }

  function positionQuickTooltip(tip, chip) {
    const rect = chip.getBoundingClientRect();
    const tipRect = tip.getBoundingClientRect();
    const margin = 10;
    const preferred = rect.left + rect.width / 2 - tipRect.width / 2;
    let left = Math.min(preferred, window.innerWidth - tipRect.width - margin);
    left = Math.max(margin, left);
    let top = rect.top - tipRect.height - 8;
    let placement = 'top';
    if (top < margin) {
      top = rect.bottom + 8;
      placement = 'bottom';
      if (top + tipRect.height > window.innerHeight - margin) {
        top = Math.max(margin, window.innerHeight - tipRect.height - margin);
      }
    }
    tip.style.left = `${Math.round(left)}px`;
    tip.style.top = `${Math.round(top)}px`;
    tip.dataset.placement = placement;
  }

  function hideQuickTooltip() {
    if (quickTooltipTimer) {
      clearTimeout(quickTooltipTimer);
      quickTooltipTimer = 0;
    }
    quickTooltipPendingChip = null;
    quickTooltipChip = null;
    const tip = $('quickTooltip');
    if (tip && tip.hidden !== true) tip.hidden = true;
  }

  function handleQuickTooltipViewportChange() {
    const tip = $('quickTooltip');
    if (!tip || tip.hidden || !quickTooltipChip) return;
    if (!quickTooltipChip.isConnected) {
      hideQuickTooltip();
      return;
    }
    const rect = quickTooltipChip.getBoundingClientRect();
    if (
      rect.bottom < 0
      || rect.top > window.innerHeight
      || rect.right < 0
      || rect.left > window.innerWidth
    ) {
      hideQuickTooltip();
      return;
    }
    positionQuickTooltip(tip, quickTooltipChip);
  }

  function showQuickTooltip(chip) {
    const tip = $('quickTooltip');
    if (!tip || !chip.isConnected) return;
    const index = quickChipIndex(chip);
    if (index < 0 || index >= state.quickCommands.length) return;
    quickTooltipChip = chip;
    quickTooltipPendingChip = null;
    renderQuickTooltip(tip, state.quickCommands[index], index);
    tip.hidden = false;
    positionQuickTooltip(tip, chip);
  }

  function scheduleQuickTooltip(chip) {
    const tip = $('quickTooltip');
    if (!tip) return;
    if (quickTooltipChip === chip && !tip.hidden) return;
    if (quickTooltipTimer && quickTooltipPendingChip === chip) return;
    if (quickTooltipTimer) clearTimeout(quickTooltipTimer);
    quickTooltipPendingChip = chip;
    quickTooltipTimer = setTimeout(() => {
      quickTooltipTimer = 0;
      quickTooltipPendingChip = null;
      if (!chip.isConnected) return;
      const wrap = $('quickChips');
      if (!wrap || !wrap.contains(chip)) return;
      showQuickTooltip(chip);
    }, QUICK_TOOLTIP_DELAY);
  }

  function quickChipActionButton(target) {
    return target.closest('.quick-period, .quick-edit, .quick-remove');
  }

  function handleQuickChipsMouseOver(event) {
    const target = event.target instanceof Element ? event.target : null;
    if (!target) return;
    const chip = target.closest('.quick-chip');
    const wrap = $('quickChips');
    if (!chip || !wrap || !wrap.contains(chip)) {
      hideQuickTooltip();
      return;
    }
    if (quickChipActionButton(target)) {
      hideQuickTooltip();
      return;
    }
    scheduleQuickTooltip(chip);
  }

  function handleQuickChipsMouseOut(event) {
    const target = event.target instanceof Element ? event.target : null;
    if (!target) return;
    const chip = target.closest('.quick-chip');
    if (!chip) return;
    const related = event.relatedTarget instanceof Node ? event.relatedTarget : null;
    if (related && chip.contains(related)) return;
    hideQuickTooltip();
  }

  function handleQuickChipsFocusIn(event) {
    const target = event.target instanceof Element ? event.target : null;
    if (!target) return;
    const chip = target.closest('.quick-chip');
    if (!chip) return;
    if (quickChipActionButton(target)) {
      hideQuickTooltip();
      return;
    }
    let focusVisible = true;
    try {
      focusVisible = target.matches(':focus-visible');
    } catch (_) {
      focusVisible = true;
    }
    if (!focusVisible) return;
    scheduleQuickTooltip(chip);
  }

  function handleQuickChipsFocusOut(event) {
    const target = event.target instanceof Element ? event.target : null;
    if (!target) return;
    const chip = target.closest('.quick-chip');
    if (!chip) return;
    const related = event.relatedTarget instanceof Node ? event.relatedTarget : null;
    if (related && chip.contains(related)) return;
    hideQuickTooltip();
  }

  function renderQuickCommands() {
    hideQuickTooltip();
    const wrap = $('quickChips');
    wrap.textContent = '';
    wrap.classList.toggle('is-offline', !(state.status && state.status.connected));
    if (!state.quickCommands.length) {
      const empty = document.createElement('span');
      empty.className = 'quick-empty';
      empty.textContent = '暂无快捷指令';
      wrap.appendChild(empty);
      return;
    }
    state.quickCommands.forEach((command, index) => {
      const runningHere = Boolean(state.periodic.running && state.periodicIndex === index);
      const chip = document.createElement('span');
      chip.className = `quick-chip${runningHere ? ' is-periodic-running' : ''}`;

      if (command.format === 'hex') {
        const formatBadge = document.createElement('span');
        formatBadge.className = 'quick-badge quick-badge-format';
        formatBadge.textContent = 'HEX';
        chip.appendChild(formatBadge);
      }

      const sendButton = document.createElement('button');
      sendButton.type = 'button';
      sendButton.className = 'quick-send';
      sendButton.textContent = command.label || command.text;
      sendButton.setAttribute('aria-label', quickCommandTitle(command));
      sendButton.dataset.quickSend = String(index);

      const periodEnabled = Number(command.intervalMs) > 0;
      let periodButton = null;
      if (periodEnabled) {
        periodButton = document.createElement('button');
        periodButton.type = 'button';
        periodButton.className = `quick-period${runningHere ? ' is-running' : ''}`;
        periodButton.innerHTML = `<svg class="icon"><use href="${runningHere ? '#i-stop' : '#i-clock'}"/></svg>`;
        periodButton.title = runningHere
          ? `停止周期发送（已发送 ${Number(state.periodic.sent) || 0} 次）`
          : `开始周期发送：每 ${command.intervalMs} ms，${command.count > 0 ? `共 ${command.count} 次` : '一直发送'}`;
        periodButton.setAttribute('aria-label', runningHere
          ? `停止周期发送：${command.text}`
          : `开始周期发送：${command.text}`);
        periodButton.setAttribute('aria-pressed', String(runningHere));
        periodButton.dataset.quickPeriod = String(index);
      }

      const editButton = document.createElement('button');
      editButton.type = 'button';
      editButton.className = 'quick-edit';
      editButton.innerHTML = '<svg class="icon"><use href="#i-edit"/></svg>';
      editButton.title = '编辑快捷指令';
      editButton.setAttribute('aria-label', `编辑快捷指令：${command.text}`);
      editButton.dataset.quickEdit = String(index);

      const removeButton = document.createElement('button');
      removeButton.type = 'button';
      removeButton.className = 'quick-remove';
      removeButton.textContent = '×';
      removeButton.title = '删除快捷指令';
      removeButton.setAttribute('aria-label', `删除快捷指令：${command.text}`);
      removeButton.dataset.quickRemove = String(index);

      chip.append(sendButton);
      if (periodButton) chip.append(periodButton);
      chip.append(editButton, removeButton);
      wrap.appendChild(chip);
    });
  }

  function openQuickForm(command = null, index = -1) {
    state.quickEditingIndex = index;
    $('quickForm').hidden = false;
    $('addQuickBtn').hidden = true;
    $('quickEditIndex').value = String(index);
    $('quickInput').value = command ? command.text : '';
    $('quickFormatSelect').value = command ? command.format : 'text';
    state.quickFormFormat = command ? command.format : 'text';
    state.quickFormEscaped = Boolean(command && command.escaped && command.format === 'text');
    $('quickEndingSelect').value = command && QUICK_ENDINGS.includes(command.lineEnding)
      ? command.lineEnding
      : 'none';
    $('quickCount').value = command && command.count > 0 ? String(command.count) : '';
    $('quickInterval').value = command && command.intervalMs > 0 ? String(command.intervalMs) : '';
    $('quickSaveBtn').textContent = index >= 0 ? '更新' : '保存';
    $('quickInput').focus();
    $('quickInput').select();
  }

  function closeQuickForm() {
    state.quickEditingIndex = -1;
    state.quickFormFormat = 'text';
    state.quickFormEscaped = false;
    $('quickForm').hidden = true;
    $('addQuickBtn').hidden = false;
    $('quickEditIndex').value = '-1';
    $('quickInput').value = '';
    $('quickFormatSelect').value = 'text';
    $('quickEndingSelect').value = 'none';
    $('quickCount').value = '';
    $('quickInterval').value = '';
    $('quickSaveBtn').textContent = '保存';
  }

  function handleQuickFormatChange() {
    const select = $('quickFormatSelect');
    const nextFormat = select.value === 'hex' ? 'hex' : 'text';
    const previousFormat = state.quickFormFormat;
    if (nextFormat === previousFormat) return;
    const input = $('quickInput');
    const value = input.value;
    if (previousFormat === 'hex' && nextFormat === 'text') {
      if (value.trim()) {
        const bytes = hexToBytes(value);
        if (!bytes) {
          showToast('HEX 格式有误，无法自动转换为文本', 'error');
          select.value = 'hex';
          return;
        }
        input.value = bytesToDisplayText(bytes);
        state.quickFormEscaped = true;
      } else {
        state.quickFormEscaped = false;
      }
    } else if (previousFormat === 'text' && nextFormat === 'hex') {
      const bytes = state.quickFormEscaped
        ? decodeQuickTextEscapes(value)
        : new TextEncoder().encode(value);
      input.value = bytesToHexSpaced(bytes);
      state.quickFormEscaped = false;
    }
    state.quickFormFormat = nextFormat;
  }

  function handleQuickSubmit(event) {
    event.preventDefault();
    const value = $('quickInput').value.trim();
    if (!value) {
      showToast('请输入快捷指令内容', 'info');
      $('quickInput').focus();
      return;
    }
    const format = $('quickFormatSelect').value === 'hex' ? 'hex' : 'text';
    const lineEnding = QUICK_ENDINGS.includes($('quickEndingSelect').value) ? $('quickEndingSelect').value : 'none';
    if (format === 'hex') {
      const parsed = parseHexInput(value);
      if (!parsed.ok) {
        showToast(`HEX 格式有误：${parsed.error}`, 'error');
        $('quickInput').focus();
        return;
      }
      if (parsed.bytes === 0) {
        showToast('请输入 HEX 数据', 'info');
        $('quickInput').focus();
        return;
      }
    }
    const rawCount = $('quickCount').value.trim();
    let countValue = rawCount === '' ? 0 : Number(rawCount);
    if (!Number.isInteger(countValue) || countValue < 0 || countValue > 1000000) {
      showToast('周期发送次数需为 0 ~ 1000000 的整数（留空或 0 表示一直发送）', 'error');
      $('quickCount').focus();
      return;
    }
    const rawInterval = $('quickInterval').value.trim();
    let intervalValue = 0;
    if (rawInterval !== '') {
      intervalValue = Number(rawInterval);
      if (!Number.isInteger(intervalValue) || intervalValue < 1 || intervalValue > 3600000) {
        showToast('周期需为 1 ~ 3600000 ms 的整数（留空表示不启用周期发送）', 'error');
        $('quickInterval').focus();
        return;
      }
    }
    if (intervalValue === 0) {
      if (countValue > 0) {
        showToast('填写发送次数时请同时填写周期；单次指令请将次数和周期都留空', 'error');
        $('quickInterval').focus();
        return;
      }
      countValue = 0;
    }
    const rawIndex = Number($('quickEditIndex').value);
    const editing = Number.isInteger(rawIndex) && rawIndex >= 0 && rawIndex < state.quickCommands.length;
    const previousCommand = editing ? state.quickCommands[rawIndex] : null;
    const next = { text: value, format, lineEnding, count: countValue, intervalMs: intervalValue };
    if (format === 'text' && state.quickFormFormat === 'text' && state.quickFormEscaped) {
      next.escaped = true;
    }
    const key = quickCommandKey(next);
    if (previousCommand && previousCommand.label) next.label = previousCommand.label;
    const duplicate = state.quickCommands.some((item, index) => index !== rawIndex && quickCommandKey(item) === key);
    if (duplicate) {
      showToast('相同的快捷指令已存在', 'info');
      return;
    }
    if (editing && state.periodic.running && state.periodicIndex === rawIndex) {
      stopPeriodic('', true);
    }
    if (editing) {
      state.quickCommands[rawIndex] = next;
    } else {
      if (state.quickCommands.length >= QUICK_LIMIT) {
        showToast(`最多保存 ${QUICK_LIMIT} 条快捷指令`, 'info');
        return;
      }
      state.quickCommands.push(next);
    }
    saveQuickCommands();
    renderQuickCommands();
    closeQuickForm();
    $('addQuickBtn').focus();
    showToast(editing ? '快捷指令已更新' : '快捷指令已保存', 'success', 2000);
  }

  async function quickSend(index) {
    const command = state.quickCommands[index];
    if (command === undefined) return;
    if (!state.status || !state.status.connected) {
      showToast('请先连接串口，再使用快捷指令', 'info');
      return;
    }
    if (state.sending) return;
    const lineEnding = QUICK_ENDINGS.includes(command.lineEnding) ? command.lineEnding : 'none';
    state.sending = true;
    updateComposerPreview();
    try {
      const request = quickCommandRequest(command, lineEnding);
      await writeSerial(request.data, request.format, request.lineEnding, 'web');
      pushHistory(command.text);
      scheduleStatusRefresh();
    } catch (err) {
      showToast(err.message || '快捷指令发送失败', 'error', 5200);
      if (err.status === 409) await refreshStatusQuiet();
    } finally {
      state.sending = false;
      updateComposerPreview();
    }
  }

  function handleQuickClick(event) {
    const periodButton = event.target.closest('[data-quick-period]');
    if (periodButton) {
      const index = Number(periodButton.dataset.quickPeriod);
      if (!Number.isInteger(index) || index < 0 || index >= state.quickCommands.length) return;
      toggleQuickPeriodic(index);
      return;
    }
    const sendButton = event.target.closest('[data-quick-send]');
    if (sendButton) {
      quickSend(Number(sendButton.dataset.quickSend));
      return;
    }
    const editButton = event.target.closest('[data-quick-edit]');
    if (editButton) {
      const index = Number(editButton.dataset.quickEdit);
      if (!Number.isInteger(index) || index < 0 || index >= state.quickCommands.length) return;
      openQuickForm(state.quickCommands[index], index);
      return;
    }
    const removeButton = event.target.closest('[data-quick-remove]');
    if (removeButton) {
      const index = Number(removeButton.dataset.quickRemove);
      if (!Number.isInteger(index) || index < 0 || index >= state.quickCommands.length) return;
      const removed = state.quickCommands[index];
      if (state.periodic.running) stopPeriodic('', true);
      state.quickCommands.splice(index, 1);
      saveQuickCommands();
      renderQuickCommands();
      showToast(`已删除快捷指令：${removed.text}`, 'info', 2000);
    }
  }

  // ---------------------------------------------------------------------
  // 快捷指令周期发送
  // ---------------------------------------------------------------------

  function normalizePeriodicState(periodic) {
    if (!periodic || typeof periodic !== 'object') {
      return {
        running: false,
        sent: 0,
        limit: 0,
        period_ms: 0,
        source: null,
        completed: false,
        cancelled: false,
        last_error: null,
      };
    }
    return {
      ...periodic,
      running: Boolean(periodic.running),
      sent: Number(periodic.sent) || 0,
      limit: Number(periodic.limit) || 0,
      period_ms: Number(periodic.period_ms) || 0,
    };
  }

  function applyServerPeriodic(periodic, options = {}) {
    const previous = state.periodic || {};
    const wasRunning = Boolean(previous.running);
    const next = normalizePeriodicState(periodic);
    const wasSent = Number(previous.sent) || 0;
    state.periodic = next;
    if (!next.running && !wasRunning) state.periodicIndex = -1;
    if (wasRunning && !next.running) {
      const index = state.periodicIndex;
      state.periodicIndex = -1;
      if (next.completed && !options.silent) {
        const command = index >= 0 ? state.quickCommands[index] : null;
        showToast(
          `周期发送完成${command ? ` · ${command.text}` : ''} · 共 ${next.sent} 次`,
          'success',
          2400,
        );
      }
    }
    const changed = wasRunning !== next.running || wasSent !== next.sent || previous.source !== next.source;
    if (wasRunning !== next.running) renderQuickCommands();
    updateAutomationBadge();
    return changed;
  }

  function updateAutomationBadge() {
    const badge = $('automationBadge');
    const p = state.periodic || {};
    const running = Boolean(p.running);
    badge.hidden = !running;
    badge.classList.toggle('is-running', running);
    if (!running) return;
    const limit = Number(p.limit) || 0;
    const sent = Number(p.sent) || 0;
    const periodMs = Math.round(Number(p.period_ms) || 0);
    $('automationBadgeText').textContent = limit > 0
      ? `周期发送 · ${sent}/${limit} 次`
      : `周期发送 · ${periodMs} ms · ${sent} 次`;
    badge.title = `周期发送运行中（${p.source || 'server'}），点击停止`;
    const activeButton = document.querySelector('#quickChips .quick-period.is-running');
    if (activeButton) activeButton.title = `停止周期发送（已发送 ${sent} 次）`;
  }

  async function stopPeriodic(message, silent = false) {
    const wasRunning = Boolean(state.periodic.running);
    try {
      const result = await api('/api/serial/periodic/stop', { method: 'POST' });
      state.periodicIndex = -1;
      applyServerPeriodic(result && result.periodic, { silent: true });
      renderQuickCommands();
      updateAutomationBadge();
      scheduleStatusRefresh();
    } catch (err) {
      if (!(err instanceof ApiError && err.status === 401)) {
        showToast(err.message || '停止周期发送失败', 'error', 5200);
      }
    }
    if (message) showToast(message, 'info', 2800);
    else if (wasRunning && !silent) showToast('周期发送已停止', 'info', 1800);
  }

  async function startPeriodicForQuick(index) {
    const command = state.quickCommands[index];
    if (!command) return;
    if (!state.status || !state.status.connected) {
      showToast('请先连接串口，再启动周期发送', 'info');
      return;
    }
    const lineEnding = QUICK_ENDINGS.includes(command.lineEnding) ? command.lineEnding : 'none';
    const limit = Number.isInteger(command.count) && command.count > 0 ? command.count : 0;
    const rawInterval = Number(command.intervalMs);
    if (!Number.isInteger(rawInterval) || rawInterval < 1 || rawInterval > 3600000) {
      showToast('该快捷指令未设置有效周期（1 ~ 3600000 ms），请先编辑后重试', 'error');
      return;
    }
    const intervalMs = rawInterval;
    try {
      if (state.periodic.running) {
        await api('/api/serial/periodic/stop', { method: 'POST' });
      }
      state.periodicIndex = index;
      const request = quickCommandRequest(command, lineEnding);
      const result = await api('/api/serial/periodic', {
        method: 'POST',
        body: {
          data: request.data,
          format: request.format,
          line_ending: request.lineEnding,
          count: limit,
          period_ms: intervalMs,
          source: 'web',
        },
      });
      applyServerPeriodic(result && result.periodic, { silent: true });
      renderQuickCommands();
      updateAutomationBadge();
      scheduleStatusRefresh();
    } catch (err) {
      state.periodicIndex = -1;
      renderQuickCommands();
      updateAutomationBadge();
      if (!(err instanceof ApiError && err.status === 401)) {
        showToast(err.message || '启动周期发送失败', 'error', 5200);
        if (err.status === 409) await refreshStatusQuiet();
      }
    }
  }

  function toggleQuickPeriodic(index) {
    if (state.periodic.running && state.periodicIndex === index) {
      stopPeriodic();
      return;
    }
    startPeriodicForQuick(index);
  }

  // ---------------------------------------------------------------------
  // 固件文件 / HTTP 上传下载 / TFTP
  // ---------------------------------------------------------------------

  function isLocalHostName(hostname) {
    const value = String(hostname || '').toLowerCase().replace(/^\[|\]$/g, '');
    return value === 'localhost' || value === '127.0.0.1' || value === '::1';
  }

  function preferredFileBase(bases) {
    if (!Array.isArray(bases) || !bases.length) return '';
    const current = String(window.location.hostname || '').toLowerCase().replace(/^\[|\]$/g, '');
    let sameHost = '';
    let lan = '';
    for (const base of bases) {
      try {
        const host = new URL(base).hostname.toLowerCase().replace(/^\[|\]$/g, '');
        if (host === current) sameHost = base;
        if (!isLocalHostName(host) && !lan) lan = base;
      } catch (_) {
        /* ignore invalid url */
      }
    }
    if (!isLocalHostName(current) && sameHost) return sameHost;
    return lan || sameHost || bases[0];
  }

  function setFileMessage(text, isError = false) {
    const message = $('fileMessage');
    if (!message) return;
    message.textContent = text || '';
    message.title = text || '';
    message.classList.toggle('is-error', Boolean(isError));
  }

  function applyFilesPayload(payload) {
    if (!payload || typeof payload !== 'object') return;
    state.filesConfig = payload;
    state.files = Array.isArray(payload.files) ? payload.files : [];
    state.fileHttpBases = Array.isArray(payload.http_bases) ? payload.http_bases : [];
    state.fileTftpBases = Array.isArray(payload.tftp_bases) ? payload.tftp_bases : [];
    state.fileTftp = payload.tftp && typeof payload.tftp === 'object'
      ? payload.tftp
      : { enabled: false, running: false };
    const directory = payload.directory || '';
    const defaultDirectory = payload.default_directory || '';
    const input = $('fileDirInput');
    if (input) {
      if (document.activeElement !== input) input.value = directory;
      input.title = `当前目录：${directory}${defaultDirectory ? `\n默认目录：${defaultDirectory}` : ''}`;
    }
    if (!state.fileFilterEditing) renderUploadFilterControls();
    $('fileCount').textContent = String(state.files.length);
    $('filePanelCount').textContent = `${state.files.length} 个文件`;
    const httpBase = preferredFileBase(state.fileHttpBases) || `${window.location.origin}/api/files/download`;
    const tftpBase = preferredFileBase(state.fileTftpBases);
    $('fileHttpBase').textContent = httpBase;
    $('fileHttpBase').title = state.fileHttpBases.length ? state.fileHttpBases.join('\n') : httpBase;
    $('fileTftpBase').textContent = tftpBase || ((state.fileTftp.enabled === false) ? '已关闭' : '未启动');
    $('fileTftpBase').title = state.fileTftpBases.join('\n') || state.fileTftp.error || '';
    if (Array.isArray(payload.transfers)) {
      // 服务端快照按最新在前返回；按时间正序写入 Map，保证日志按最新在前展示
      payload.transfers.slice().reverse().forEach((transfer) => {
        if (transfer && transfer.id) {
          state.fileTransfers.set(transfer.id, {
            ...(state.fileTransfers.get(transfer.id) || {}),
            ...transfer,
          });
        }
      });
    }
    renderFileList();
    renderFileTransfers();
    updateFileOpenButton();
    renderTransferLogIfOpen();
  }

  const FILE_SOURCE_LABELS = {
    web: 'Web',
    mcp: 'MCP',
    'mcp-http': 'HTTP MCP',
    'mcp-stdio': 'stdio MCP',
    http: 'HTTP',
    tftp: 'TFTP',
    rest: 'REST',
  };

  function fileSourceLabel(source) {
    const key = String(source || '').trim();
    return FILE_SOURCE_LABELS[key] || (key || 'HTTP');
  }

  function uploadExtensionsText(extensions) {
    if (!Array.isArray(extensions) || !extensions.length) return '';
    if (extensions.includes('*')) return '*';
    return extensions.map((ext) => `.${String(ext).replace(/^\.+/, '')}`).join(', ');
  }

  function currentUploadExtensions() {
    const config = state.filesConfig;
    return config && Array.isArray(config.upload_extensions) ? config.upload_extensions : [];
  }

  function uploadFilterLabel() {
    if (!state.filesConfig) return '';
    const extensions = currentUploadExtensions();
    if (extensions.includes('*')) return '所有文件';
    if (!extensions.length) return '未允许任何类型';
    return uploadExtensionsText(extensions);
  }

  function uploadFileAllowed(name) {
    if (!state.filesConfig) return true;
    const extensions = currentUploadExtensions();
    if (extensions.includes('*')) return true;
    if (!extensions.length) return false;
    const lowered = String(name || '').toLowerCase();
    return extensions.some((ext) => lowered.endsWith(`.${String(ext).toLowerCase()}`));
  }

  const FILE_METHOD_KEYS = ['http', 'tftp', 'mcp', 'rest'];
  const FILE_METHOD_LABELS = {
    http: 'HTTP',
    tftp: 'TFTP',
    mcp: 'MCP',
    rest: 'REST',
  };

  function transferMethodKey(transfer) {
    const method = String(transfer && transfer.method || '').trim().toLowerCase();
    if (FILE_METHOD_KEYS.includes(method)) return method;
    const source = String(transfer && transfer.source || '').trim().toLowerCase();
    if (source === 'tftp') return 'tftp';
    if (source === 'rest') return 'rest';
    if (source === 'mcp' || source.startsWith('mcp-')) return 'mcp';
    return 'http';
  }

  function transferMethodLabel(transfer) {
    const direction = transfer && transfer.direction === 'upload' ? '上传' : '下载';
    const method = transferMethodKey(transfer);
    const source = String(transfer && transfer.source || '').trim().toLowerCase();
    if (method === 'mcp') {
      if (source === 'mcp-http') return `HTTP MCP ${direction}`;
      if (source === 'mcp-stdio') return `stdio MCP ${direction}`;
      return `MCP ${direction}`;
    }
    if (method === 'rest') return `REST ${direction}`;
    if (method === 'tftp') return `TFTP ${direction}`;
    if (method === 'http') return `HTTP ${direction}`;
    return `${FILE_METHOD_LABELS[method] || method.toUpperCase()} ${direction}`;
  }

  function transferClientIp(transfer) {
    const raw = String(transfer && transfer.client_ip || '').trim();
    if (!raw) return '';
    if (raw.toLowerCase() === 'local') return 'local';
    return raw;
  }

  function transferClientIpLabel(transfer) {
    const ip = transferClientIp(transfer);
    if (!ip) return 'IP 未知';
    if (ip === 'local') return '本机';
    return `IP ${ip}`;
  }

  function transferClientIpTitle(transfer) {
    const ip = transferClientIp(transfer);
    if (!ip) return '未记录来源 IP';
    if (ip === 'local') return '本机进程（无网络来源 IP）';
    return `来源 IP：${ip}`;
  }

  function transferMetaTitle(transfer) {
    return `来源：${fileSourceLabel(transfer && transfer.source)} · 方式：${transferMethodLabel(transfer)} · ${transferClientIpTitle(transfer)}`;
  }

  function makeTransferId(prefix = 'tr') {
    return `${prefix}-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;
  }

  function transferPercent(transfer) {
    if (!transfer) return 0;
    if (transfer.status === 'completed') return 100;
    const total = Number(transfer.bytes_total) || 0;
    const done = Number(transfer.bytes_done) || 0;
    if (total <= 0) return 0;
    return Math.max(0, Math.min(100, Math.round((done / total) * 100)));
  }

  function activeTransferForFile(name) {
    let result = null;
    for (const transfer of state.fileTransfers.values()) {
      if (transfer && transfer.status === 'active' && transfer.filename === name) result = transfer;
    }
    return result;
  }

  function applyFileTransfer(transfer) {
    if (!transfer || !transfer.id) return;
    const previous = state.fileTransfers.get(transfer.id) || {};
    state.fileTransfers.set(transfer.id, { ...previous, ...transfer });
    renderFileTransfers();
    renderFileList();
    updateFileOpenButton();
    renderTransferLogIfOpen();
  }

  function reportFileTransfer(record, { send = true } = {}) {
    applyFileTransfer(record);
    if (send && state.ws && state.ws.readyState === 1) {
      try {
        state.ws.send(JSON.stringify({ type: 'file_transfer_report', transfer: record }));
      } catch (_) {
        /* ignore */
      }
    }
  }

  function updateFileOpenButton() {
    const button = $('fileOpenBtn');
    const use = $('fileOpenIconUse');
    if (!button || !use) return;
    const active = Array.from(state.fileTransfers.values()).filter(
      (transfer) => transfer && transfer.status === 'active',
    );
    const hasUpload = active.some((transfer) => transfer.direction === 'upload');
    const hasDownload = active.some((transfer) => transfer.direction === 'download');
    let icon = '#i-files';
    let cls = '';
    if (hasUpload && hasDownload) {
      icon = '#i-refresh';
      cls = 'is-transferring';
    } else if (hasUpload) {
      icon = '#i-upload';
      cls = 'is-uploading';
    } else if (hasDownload) {
      icon = '#i-download';
      cls = 'is-downloading';
    }
    use.setAttribute('href', icon);
    button.classList.remove('is-uploading', 'is-downloading', 'is-transferring');
    if (cls) button.classList.add(cls);
    if (active.length) {
      const sample = active[0];
      const pct = transferPercent(sample);
      const more = active.length > 1 ? `（共 ${active.length} 个进行中任务）` : '';
      button.title = `${sample.direction === 'upload' ? '正在上传' : '正在下载'} ${sample.filename} ${pct}% · ${transferMethodLabel(sample)} · ${transferClientIpLabel(sample)}${more}`;
    } else {
      button.title = '打开固件文件管理（HTTP 上传下载 / TFTP）';
    }
  }

  function renderFileTransfers() {
    const wrap = $('fileTransfers');
    const list = $('fileTransfersList');
    if (!wrap || !list) return;
    const all = Array.from(state.fileTransfers.values()).filter(Boolean);
    // 主弹窗「传输进度」只显示进行中的任务；完成 / 失败 / 取消后自动消失并写入「查看日志」
    const visible = all.filter((transfer) => transfer.status === 'active').reverse();
    const logButton = $('fileTransferLogBtn');
    if (logButton) {
      logButton.title = all.length
        ? `查看上传 / 下载传输日志（${all.length} 条）`
        : '查看上传 / 下载传输日志';
    }
    wrap.hidden = visible.length === 0;
    list.textContent = '';
    visible.forEach((transfer) => {
      const directionLabel = transfer.direction === 'upload' ? '上传' : '下载';
      const pct = transferPercent(transfer);
      const row = document.createElement('div');
      row.className = `transfer-row is-${transfer.direction} is-${transfer.status}`;

      const icon = document.createElement('span');
      icon.className = 'transfer-icon';
      icon.innerHTML = `<svg class="icon"><use href="#i-${transfer.direction === 'upload' ? 'upload' : 'download'}"/></svg>`;

      const main = document.createElement('div');
      main.className = 'transfer-main';
      const head = document.createElement('div');
      head.className = 'transfer-head';
      const name = document.createElement('span');
      name.className = 'transfer-name';
      name.textContent = transfer.filename || '';
      name.title = transfer.filename || '';
      const methodKey = transferMethodKey(transfer);
      const method = document.createElement('span');
      method.className = `transfer-method is-${methodKey}`;
      method.textContent = transferMethodLabel(transfer);
      method.title = transferMetaTitle(transfer);
      const clientIp = transferClientIp(transfer);
      const ipBadge = document.createElement('span');
      ipBadge.className = `transfer-ip${clientIp ? '' : ' is-unknown'}`;
      ipBadge.textContent = transferClientIpLabel(transfer);
      ipBadge.title = transferClientIpTitle(transfer);
      const status = document.createElement('span');
      status.className = 'transfer-status';
      if (transfer.status === 'active') {
        status.textContent = `${directionLabel}中 ${pct}% · ${formatBytes(transfer.bytes_done)} / ${formatBytes(transfer.bytes_total)}`;
      } else if (transfer.status === 'completed') {
        status.textContent = `已完成 · ${formatBytes(transfer.bytes_done || transfer.bytes_total)}`;
      } else if (transfer.status === 'failed') {
        status.textContent = `失败${transfer.error ? `：${transfer.error}` : ''}`;
      } else {
        status.textContent = '已取消';
      }
      head.append(name, method, ipBadge, status);

      const bar = document.createElement('div');
      bar.className = 'transfer-bar';
      const fill = document.createElement('span');
      fill.style.width = `${pct}%`;
      bar.appendChild(fill);
      main.append(head, bar);
      row.append(icon, main);
      list.appendChild(row);
    });
  }

  function transferLogStatusText(transfer) {
    if (transfer.status === 'active') {
      const directionLabel = transfer.direction === 'upload' ? '上传中' : '下载中';
      return `${directionLabel} ${transferPercent(transfer)}%`;
    }
    if (transfer.status === 'completed') return '已完成';
    if (transfer.status === 'failed') return '失败';
    if (transfer.status === 'cancelled') return '已取消';
    return String(transfer.status || '未知');
  }

  function renderTransferLog() {
    const modal = $('transferLogModal');
    const list = $('transferLogList');
    const empty = $('transferLogEmpty');
    const countLabel = $('transferLogCount');
    if (!modal || !list || !empty) return;
    const ordered = Array.from(state.fileTransfers.values()).filter(Boolean).reverse();
    if (countLabel) countLabel.textContent = `${ordered.length} 条`;
    list.textContent = '';
    list.hidden = ordered.length === 0;
    empty.hidden = ordered.length > 0;
    ordered.forEach((transfer) => {
      const direction = transfer.direction === 'upload' ? 'upload' : 'download';
      const statusKey = ['active', 'completed', 'failed', 'cancelled'].includes(transfer.status)
        ? transfer.status
        : 'cancelled';
      const row = document.createElement('div');
      row.className = `transfer-log-row is-${direction} is-${statusKey}`;
      row.title = transferMetaTitle(transfer);

      const icon = document.createElement('span');
      icon.className = 'transfer-icon';
      icon.innerHTML = `<svg class="icon"><use href="#i-${direction}"/></svg>`;

      const main = document.createElement('div');
      main.className = 'transfer-log-main';

      const top = document.createElement('div');
      top.className = 'transfer-log-top';
      const time = document.createElement('span');
      time.className = 'transfer-log-time mono';
      time.textContent = transfer.updated_at || transfer.started_at || '';
      time.title = `开始：${transfer.started_at || '-'}\n更新：${transfer.updated_at || '-'}`;
      const methodKey = transferMethodKey(transfer);
      const method = document.createElement('span');
      method.className = `transfer-method is-${methodKey}`;
      method.textContent = transferMethodLabel(transfer);
      method.title = transferMetaTitle(transfer);
      const clientIp = transferClientIp(transfer);
      const ipBadge = document.createElement('span');
      ipBadge.className = `transfer-ip${clientIp ? '' : ' is-unknown'}`;
      ipBadge.textContent = transferClientIpLabel(transfer);
      ipBadge.title = transferClientIpTitle(transfer);
      const status = document.createElement('span');
      status.className = `transfer-log-status is-${statusKey}`;
      status.textContent = transferLogStatusText(transfer);
      top.append(time, method, ipBadge, status);

      const bottom = document.createElement('div');
      bottom.className = 'transfer-log-bottom';
      const name = document.createElement('span');
      name.className = 'transfer-log-name mono';
      name.textContent = transfer.filename || '';
      name.title = transfer.filename || '';
      const meta = document.createElement('span');
      meta.className = 'transfer-log-meta';
      const totalBytes = Number(transfer.bytes_total) || 0;
      const doneBytes = Number(transfer.bytes_done) || 0;
      const sizeText = transfer.status === 'completed'
        ? formatBytes(doneBytes || totalBytes)
        : (totalBytes > 0
          ? `${formatBytes(doneBytes)} / ${formatBytes(totalBytes)}`
          : formatBytes(doneBytes));
      meta.textContent = `${sizeText} · 来源 ${fileSourceLabel(transfer.source)}`;
      bottom.append(name, meta);

      const bar = document.createElement('div');
      bar.className = 'transfer-log-bar';
      const fill = document.createElement('span');
      fill.style.width = `${transferPercent(transfer)}%`;
      bar.appendChild(fill);

      main.append(top, bottom, bar);
      if (transfer.status === 'failed' && transfer.error) {
        const error = document.createElement('div');
        error.className = 'transfer-log-error';
        error.textContent = transfer.error;
        main.appendChild(error);
      }
      row.append(icon, main);
      list.appendChild(row);
    });
  }

  function renderTransferLogIfOpen() {
    const modal = $('transferLogModal');
    if (modal && !modal.hidden) renderTransferLog();
  }

  function renderFileList() {
    const list = $('fileList');
    const empty = $('fileEmpty');
    list.textContent = '';
    if (!state.files.length) {
      empty.hidden = false;
      return;
    }
    empty.hidden = true;
    state.files.forEach((file) => {
      const activeTransfer = activeTransferForFile(file.name);
      const row = document.createElement('div');
      row.className = `file-row${activeTransfer ? ` is-${activeTransfer.direction}` : ''}`;
      row.dataset.fileName = file.name;

      const fileIcon = document.createElement('span');
      fileIcon.className = `file-icon${activeTransfer ? ` is-${activeTransfer.direction}` : ''}`;
      const iconName = activeTransfer
        ? (activeTransfer.direction === 'upload' ? 'upload' : 'download')
        : 'file';
      fileIcon.innerHTML = `<svg class="icon"><use href="#i-${iconName}"/></svg>`;

      const main = document.createElement('div');
      main.className = 'file-main';
      const name = document.createElement('span');
      name.className = 'file-name';
      name.textContent = file.name;
      name.title = file.name;
      const meta = document.createElement('span');
      meta.className = 'file-meta';
      if (activeTransfer) {
        const pct = transferPercent(activeTransfer);
        meta.textContent = `${activeTransfer.direction === 'upload' ? '上传中' : '下载中'} ${pct}% · ${formatBytes(activeTransfer.bytes_done)} / ${formatBytes(activeTransfer.bytes_total)} · ${transferMethodLabel(activeTransfer)} · ${transferClientIpLabel(activeTransfer)}`;
        meta.title = transferMetaTitle(activeTransfer);
      } else {
        meta.textContent = `${formatBytes(file.size)} · ${file.modified_text || ''}`;
      }
      main.append(name, meta);
      if (activeTransfer) {
        const bar = document.createElement('div');
        bar.className = 'file-mini-progress';
        const fill = document.createElement('span');
        fill.style.width = `${transferPercent(activeTransfer)}%`;
        bar.appendChild(fill);
        main.appendChild(bar);
      }

      const actions = document.createElement('div');
      actions.className = 'file-actions';
      const addAction = (action, label, title, extraClass = '') => {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = `file-action${extraClass ? ` ${extraClass}` : ''}`;
        button.textContent = label;
        button.title = title;
        button.dataset.fileAction = action;
        button.dataset.fileName = file.name;
        actions.appendChild(button);
        return button;
      };
      addAction('download', '下载', '通过 HTTP 下载到本机');
      addAction('delete', '删除', '删除文件', 'is-danger');

      row.append(fileIcon, main, actions);
      list.appendChild(row);
    });
  }

  async function loadFiles(options = {}) {
    try {
      const payload = await api('/api/files');
      applyFilesPayload(payload);
      if (!options.silent) setFileMessage('');
      return payload;
    } catch (err) {
      if (!(err instanceof ApiError && err.status === 401) && !options.silent) {
        setFileMessage(err.message || '读取文件列表失败', true);
      }
      throw err;
    }
  }

  function openFilePanel() {
    const modal = $('fileModal');
    if (!modal.hidden) return;
    state.fileReturnFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    modal.hidden = false;
    syncPageInert();
    loadFiles().catch(() => {});
    const input = $('fileDirInput');
    try {
      input.focus({ preventScroll: true });
      input.select();
    } catch (_) {
      /* ignore */
    }
  }

  function closeFilePanel() {
    const modal = $('fileModal');
    if (!modal || modal.hidden) return;
    const logModal = $('transferLogModal');
    if (logModal && !logModal.hidden) logModal.hidden = true;
    modal.hidden = true;
    syncPageInert();
    const back = state.fileReturnFocus;
    state.fileReturnFocus = null;
    if (back && document.contains(back) && !back.closest('[inert]')) {
      try {
        back.focus({ preventScroll: true });
      } catch (_) {
        /* ignore */
      }
    }
  }

  function openTransferLog() {
    const modal = $('transferLogModal');
    if (!modal || !modal.hidden) return;
    modal.hidden = false;
    syncPageInert();
    renderTransferLog();
    loadFiles({ silent: true })
      .then(() => renderTransferLogIfOpen())
      .catch(() => {});
    const closeButton = $('transferLogCloseBtn');
    if (closeButton) {
      try {
        closeButton.focus({ preventScroll: true });
      } catch (_) {
        /* ignore */
      }
    }
  }

  function closeTransferLog() {
    const modal = $('transferLogModal');
    if (!modal || modal.hidden) return;
    modal.hidden = true;
    syncPageInert();
    const back = $('fileTransferLogBtn');
    if (back && document.contains(back) && !back.closest('[inert]')) {
      try {
        back.focus({ preventScroll: true });
      } catch (_) {
        /* ignore */
      }
    }
  }

  async function applyFileDirectory() {
    const raw = $('fileDirInput').value.trim();
    setFileMessage('正在切换目录…');
    try {
      const payload = await api('/api/files/config', {
        method: 'POST',
        body: { directory: raw },
      });
      applyFilesPayload(payload);
      $('fileDirInput').value = payload.directory || raw;
      $('fileDirInput').title = `当前目录：${payload.directory || raw}`;
      setFileMessage(raw ? '目录已更新' : '已恢复默认下载目录');
      showToast(raw ? '文件目录已更新' : '已恢复默认下载目录', 'success', 2200);
    } catch (err) {
      if (!(err instanceof ApiError && err.status === 401)) {
        setFileMessage(err.message || '切换目录失败', true);
        showToast(err.message || '切换目录失败', 'error', 5200);
      }
    }
  }

  const UPLOAD_EXTENSION_PATTERN = /^[a-z0-9][a-z0-9._+-]{0,31}$/;

  function setFileFilterStatus(text, tone = '') {
    const status = $('fileFilterStatus');
    if (!status) return;
    status.textContent = text || '';
    status.classList.toggle('is-saved', tone === 'saved');
    status.classList.toggle('is-error', tone === 'error');
  }

  function renderUploadFilterControls() {
    const config = state.filesConfig || {};
    const extensions = Array.isArray(config.upload_extensions) ? config.upload_extensions : [];
    const allowAll = extensions.includes('*');
    const busy = Boolean(state.fileFilterBusy);
    if (!allowAll) state.fileFilterLastExtensions = [...extensions];

    let editing = state.fileFilterEditing && !allowAll ? state.fileFilterEditing : null;
    if (editing && editing.mode === 'edit' && !extensions.includes(editing.ext)) {
      editing = null;
    }
    if (!editing && state.fileFilterEditing) {
      state.fileFilterEditing = null;
      state.fileFilterDraft = '';
    }

    const toggle = $('fileAllowAllToggle');
    if (toggle) {
      toggle.setAttribute('aria-checked', String(allowAll));
      toggle.disabled = busy;
    }
    const resetBtn = $('fileExtResetBtn');
    if (resetBtn) resetBtn.disabled = busy;
    const summary = $('fileFilterSummary');
    if (summary) {
      if (allowAll) summary.textContent = '允许所有文件（不过滤）';
      else if (!extensions.length) summary.textContent = '未允许任何格式';
      else summary.textContent = `已允许 ${extensions.length} 种格式`;
    }

    const tags = $('fileExtTags');
    if (tags) {
      tags.textContent = '';
      const appendChip = (ext) => {
        const chip = document.createElement('button');
        chip.type = 'button';
        chip.className = 'file-ext-chip';
        chip.dataset.editExt = ext;
        chip.disabled = busy;
        chip.title = `点击修改 .${ext}（清空后移出焦点即删除）`;
        chip.setAttribute('aria-label', `修改扩展名 .${ext}，清空后移出焦点可删除`);
        const dot = document.createElement('span');
        dot.className = 'ext-dot';
        dot.textContent = '.';
        const label = document.createElement('span');
        label.className = 'file-ext-name';
        label.textContent = ext;
        chip.append(dot, label);
        tags.appendChild(chip);
      };
      const appendEditor = (originalExt) => {
        const editor = document.createElement('span');
        editor.className = 'file-ext-chip is-editing';
        const dot = document.createElement('span');
        dot.className = 'ext-dot';
        dot.textContent = '.';
        const input = document.createElement('input');
        input.type = 'text';
        input.id = 'fileExtEditor';
        input.className = 'mono';
        input.maxLength = 32;
        input.spellcheck = false;
        input.autocomplete = 'off';
        input.value = state.fileFilterDraft;
        input.placeholder = originalExt ? '留空删除' : '输入扩展名';
        if (originalExt) {
          input.setAttribute('aria-label', `修改扩展名 .${originalExt}（清空后移出焦点即删除）`);
        } else {
          input.setAttribute('aria-label', '新扩展名（移出焦点自动保存，留空取消）');
        }
        input.addEventListener('input', () => {
          state.fileFilterDraft = input.value;
        });
        input.addEventListener('blur', commitUploadExtensionEdit);
        input.addEventListener('keydown', (event) => {
          if (event.key === 'Enter') {
            event.preventDefault();
            event.stopPropagation();
            input.blur();
          } else if (event.key === 'Escape') {
            event.preventDefault();
            event.stopPropagation();
            cancelUploadExtensionEdit();
          }
        });
        editor.append(dot, input);
        tags.appendChild(editor);
      };
      const appendNewButton = () => {
        const button = document.createElement('button');
        button.type = 'button';
        button.id = 'fileExtNewBtn';
        button.className = 'file-ext-new';
        button.disabled = busy;
        button.title = '新建允许上传的扩展名（点击输入，移出焦点自动保存）';
        button.setAttribute('aria-label', '新建允许上传的扩展名');
        const plus = document.createElement('span');
        plus.className = 'plus';
        plus.setAttribute('aria-hidden', 'true');
        plus.textContent = '+';
        const label = document.createElement('span');
        label.textContent = '新建';
        button.append(plus, label);
        tags.appendChild(button);
      };

      if (allowAll) {
        const chip = document.createElement('span');
        chip.className = 'file-ext-chip is-wildcard';
        const star = document.createElement('span');
        star.className = 'wildcard-star mono';
        star.textContent = '*';
        const text = document.createElement('span');
        text.textContent = '所有文件（不过滤）';
        chip.append(star, text);
        tags.appendChild(chip);
      } else if (editing && editing.mode === 'edit') {
        extensions.forEach((ext) => {
          if (ext === editing.ext) appendEditor(ext);
          else appendChip(ext);
        });
      } else {
        if (!extensions.length && !(editing && editing.mode === 'new')) {
          const empty = document.createElement('span');
          empty.className = 'file-ext-empty';
          empty.textContent = '未允许任何类型，当前无法上传文件';
          tags.appendChild(empty);
        }
        extensions.forEach(appendChip);
        if (editing && editing.mode === 'new') appendEditor(null);
        else appendNewButton();
      }
    }

    const fileInput = $('fileInput');
    if (fileInput) {
      const accept = typeof config.upload_accept === 'string'
        ? config.upload_accept
        : extensions.filter((ext) => ext !== '*').map((ext) => `.${ext}`).join(',');
      if (accept) fileInput.accept = accept;
      else fileInput.removeAttribute('accept');
    }
  }

  async function saveUploadExtensions(extensions, options = {}) {
    if (state.fileFilterBusy) return;
    state.fileFilterBusy = true;
    if (state.fileFilterStatusTimer) {
      clearTimeout(state.fileFilterStatusTimer);
      state.fileFilterStatusTimer = null;
    }
    setFileFilterStatus('保存中…');
    renderUploadFilterControls();
    try {
      const body = options.reset
        ? { upload_extensions: '' }
        : { upload_extensions: extensions };
      const payload = await api('/api/files/config', { method: 'POST', body });
      state.fileFilterBusy = false;
      applyFilesPayload(payload);
      setFileFilterStatus('已自动保存', 'saved');
      state.fileFilterStatusTimer = setTimeout(() => {
        state.fileFilterStatusTimer = null;
        setFileFilterStatus('');
      }, 1800);
      if (options.message) setFileMessage(options.message);
      if (options.toast) showToast(options.message || '上传类型过滤已更新', 'success', 2200);
    } catch (err) {
      state.fileFilterBusy = false;
      renderUploadFilterControls();
      setFileFilterStatus('保存失败', 'error');
      if (!(err instanceof ApiError && err.status === 401)) {
        const message = err.message || '上传类型过滤更新失败';
        setFileMessage(message, true);
        showToast(message, 'error', 5200);
      }
    }
  }

  function normalizeUploadExtensionInput(value) {
    return String(value || '').trim().toLowerCase().replace(/^\.+/, '');
  }

  function focusUploadExtensionEditor(selectAll = false) {
    const input = $('fileExtEditor');
    if (!input) return;
    try {
      input.focus({ preventScroll: true });
      if (selectAll) input.select();
    } catch (_) {
      input.focus();
    }
  }

  function startNewUploadExtension() {
    if (state.fileFilterBusy) return;
    if (currentUploadExtensions().includes('*')) return;
    state.fileFilterEditing = { mode: 'new' };
    state.fileFilterDraft = '';
    renderUploadFilterControls();
    focusUploadExtensionEditor(false);
  }

  function startEditUploadExtension(ext) {
    if (state.fileFilterBusy || !ext) return;
    const active = currentUploadExtensions().filter((item) => item !== '*');
    if (!active.includes(ext)) return;
    state.fileFilterEditing = { mode: 'edit', ext };
    state.fileFilterDraft = ext;
    renderUploadFilterControls();
    focusUploadExtensionEditor(true);
  }

  function cancelUploadExtensionEdit() {
    state.fileFilterEditing = null;
    state.fileFilterDraft = '';
    renderUploadFilterControls();
  }

  function commitUploadExtensionEdit() {
    const editing = state.fileFilterEditing;
    if (!editing) return;
    const input = $('fileExtEditor');
    const raw = input ? input.value : (state.fileFilterDraft || '');
    state.fileFilterEditing = null;
    state.fileFilterDraft = '';
    const active = currentUploadExtensions().filter((item) => item !== '*');
    const trimmed = String(raw || '').trim();

    if (!trimmed) {
      if (editing.mode === 'edit') {
        const next = active.filter((item) => item !== editing.ext);
        saveUploadExtensions(next, { message: `已删除 .${editing.ext}` });
      } else {
        renderUploadFilterControls();
      }
      return;
    }

    if (trimmed === '*' || trimmed === '.*') {
      saveUploadExtensions(['*'], { message: '已允许所有文件' });
      return;
    }

    const normalized = normalizeUploadExtensionInput(trimmed);
    if (
      !normalized
      || normalized.includes('..')
      || !UPLOAD_EXTENSION_PATTERN.test(normalized)
    ) {
      const message = `扩展名格式无效：${trimmed}（仅支持字母、数字、点、下划线、加号和连字符）`;
      setFileFilterStatus('输入有误', 'error');
      setFileMessage(message, true);
      showToast(message, 'error', 4200);
      renderUploadFilterControls();
      return;
    }

    if (editing.mode === 'new') {
      if (active.includes(normalized)) {
        setFileFilterStatus('扩展名已存在', 'error');
        showToast(`扩展名已存在：.${normalized}`, 'info', 2200);
        renderUploadFilterControls();
        return;
      }
      if (active.length >= 64) {
        showToast('允许上传的扩展名最多 64 个', 'error', 4200);
        renderUploadFilterControls();
        return;
      }
      saveUploadExtensions([...active, normalized], { message: `已添加 .${normalized}` });
      return;
    }

    const oldExt = editing.ext;
    if (normalized === oldExt) {
      renderUploadFilterControls();
      return;
    }
    if (active.includes(normalized)) {
      setFileFilterStatus('扩展名已存在', 'error');
      showToast(`扩展名已存在：.${normalized}`, 'info', 2200);
      renderUploadFilterControls();
      return;
    }
    saveUploadExtensions(
      active.map((item) => (item === oldExt ? normalized : item)),
      { message: `已将 .${oldExt} 修改为 .${normalized}` },
    );
  }

  function toggleAllowAllUploads() {
    if (state.fileFilterBusy) return;
    const allowAll = currentUploadExtensions().includes('*');
    if (!allowAll) {
      saveUploadExtensions(['*'], { message: '已允许所有文件' });
      return;
    }
    const restore = Array.isArray(state.fileFilterLastExtensions)
      ? state.fileFilterLastExtensions
      : null;
    if (restore !== null) saveUploadExtensions(restore, { message: '已关闭「允许所有文件」' });
    else saveUploadExtensions(null, { reset: true, message: '已关闭「允许所有文件」，恢复默认类型' });
  }

  function resetUploadExtensions() {
    if (state.fileFilterBusy) return;
    saveUploadExtensions(null, {
      reset: true,
      message: '已恢复默认上传类型',
      toast: true,
    });
  }

  function handleUploadFilterClick(event) {
    const target = event.target instanceof Element ? event.target : null;
    if (!target) return;
    if (target.closest('#fileExtNewBtn')) {
      startNewUploadExtension();
      return;
    }
    const chip = target.closest('[data-edit-ext]');
    if (chip) startEditUploadExtension(chip.dataset.editExt);
  }

  function uploadSingleFile(file) {
    return new Promise((resolve, reject) => {
      const transferId = makeTransferId('up');
      const base = {
        id: transferId,
        direction: 'upload',
        filename: file.name,
        bytes_total: file.size || 0,
        bytes_done: 0,
        status: 'active',
        source: 'web',
      };
      let lastReport = 0;
      const report = (patch, force = false) => {
        const record = { ...base, ...patch };
        const now = performance.now();
        if (!force && now - lastReport < 100) {
          applyFileTransfer(record);
          return;
        }
        lastReport = now;
        reportFileTransfer(record);
      };
      report({}, true);
      const xhr = new XMLHttpRequest();
      xhr.open('POST', '/api/files/upload');
      if (state.apiKey) xhr.setRequestHeader('X-API-Key', state.apiKey);
      xhr.upload.onprogress = (event) => {
        if (event.lengthComputable) {
          const total = event.total || file.size || 0;
          const pct = total > 0 ? Math.round((event.loaded / total) * 100) : 0;
          setFileMessage(`上传中 ${file.name} ${pct}%`);
          report({ bytes_done: event.loaded, bytes_total: total });
        }
      };
      xhr.onload = () => {
        let payload = null;
        try {
          payload = JSON.parse(xhr.responseText);
        } catch (_) {
          payload = null;
        }
        if (xhr.status >= 200 && xhr.status < 300) {
          report(
            { status: 'completed', bytes_done: file.size || 0, bytes_total: file.size || 0 },
            true,
          );
          resolve(payload);
          return;
        }
        if (xhr.status === 401) onUnauthorized();
        let message = `上传失败（HTTP ${xhr.status}）`;
        if (payload && typeof payload.error === 'string') message = payload.error;
        else if (payload && typeof payload.detail === 'string') message = payload.detail;
        report({ status: 'failed', error: message }, true);
        reject(new ApiError(message, xhr.status, payload));
      };
      xhr.onerror = () => {
        const message = '上传失败：无法连接后端服务';
        report({ status: 'failed', error: message }, true);
        reject(new ApiError(message, 0, null));
      };
      const form = new FormData();
      form.append('file', file, file.name);
      form.append('transfer_id', transferId);
      xhr.send(form);
    });
  }

  async function uploadSelectedFiles(fileList) {
    const files = Array.from(fileList || []);
    if (!files.length || state.filesUploading) return;
    const allowedFiles = [];
    const rejectedFiles = [];
    files.forEach((file) => {
      if (uploadFileAllowed(file.name)) allowedFiles.push(file);
      else rejectedFiles.push(file.name);
    });
    if (rejectedFiles.length) {
      const filterLabel = uploadFilterLabel();
      const reason = filterLabel === '未允许任何类型'
        ? '当前未允许任何类型'
        : `当前仅允许：${filterLabel || '所有文件'}`;
      const message = `不允许上传该文件类型：${rejectedFiles.join('、')}（${reason}）`;
      setFileMessage(message, true);
      showToast(message, 'error', 5200);
    }
    if (!allowedFiles.length) {
      $('fileInput').value = '';
      return;
    }
    state.filesUploading = true;
    const button = $('fileUploadBtn');
    const originalLabel = button.textContent;
    button.disabled = true;
    button.textContent = '上传中…';
    try {
      for (const file of allowedFiles) {
        setFileMessage(`上传中 ${file.name} 0%`);
        await uploadSingleFile(file);
        showToast(`已上传 ${file.name}`, 'success', 2000);
      }
      await loadFiles({ silent: true });
      openFilePanel();
      if (rejectedFiles.length) {
        setFileMessage(`已上传 ${allowedFiles.length} 个，跳过 ${rejectedFiles.length} 个不允许的类型`);
      } else {
        setFileMessage(allowedFiles.length > 1 ? `已上传 ${allowedFiles.length} 个文件` : `已上传 ${allowedFiles[0].name}`);
      }
      setTimeout(() => {
        if (!state.filesUploading) setFileMessage('');
      }, 2600);
    } catch (err) {
      if (!(err instanceof ApiError && err.status === 401)) {
        setFileMessage(err.message || '上传失败', true);
        showToast(err.message || '上传失败', 'error', 5200);
      }
    } finally {
      state.filesUploading = false;
      button.disabled = false;
      button.textContent = originalLabel;
      $('fileInput').value = '';
    }
  }

  async function downloadServerFile(name) {
    setFileMessage(`下载中 ${name}`);
    const file = state.files.find((item) => item.name === name);
    const transferId = makeTransferId('down');
    const base = {
      id: transferId,
      direction: 'download',
      filename: name,
      bytes_total: file ? file.size : 0,
      bytes_done: 0,
      status: 'active',
      source: 'web',
    };
    let lastReport = 0;
    const report = (patch, force = false) => {
      const record = { ...base, ...patch };
      const now = performance.now();
      if (!force && now - lastReport < 100) {
        applyFileTransfer(record);
        return;
      }
      lastReport = now;
      reportFileTransfer(record);
    };
    report({}, true);
    let failureReported = false;
    try {
      const headers = state.apiKey ? { 'X-API-Key': state.apiKey } : {};
      const url = `/api/files/download/${encodeURIComponent(name)}?source=web&transfer_id=${encodeURIComponent(transferId)}`;
      const response = await fetch(url, { headers, cache: 'no-store' });
      if (!response.ok) {
        if (response.status === 401) onUnauthorized();
        let message = `下载失败（HTTP ${response.status}）`;
        try {
          const payload = await response.json();
          if (payload && typeof payload.error === 'string') message = payload.error;
          else if (payload && typeof payload.detail === 'string') message = payload.detail;
        } catch (_) {
          /* ignore */
        }
        throw new ApiError(message, response.status, null);
      }
      const totalHeader = Number(response.headers.get('content-length')) || base.bytes_total || 0;
      const chunks = [];
      let done = 0;
      let blob;
      if (response.body && typeof response.body.getReader === 'function') {
        const reader = response.body.getReader();
        while (true) {
          const step = await reader.read();
          if (step.done) break;
          chunks.push(step.value);
          done += step.value.length;
          report({ bytes_done: done, bytes_total: totalHeader || base.bytes_total || 0 });
        }
        blob = new Blob(chunks, {
          type: response.headers.get('content-type') || 'application/octet-stream',
        });
      } else {
        blob = await response.blob();
        done = blob.size;
      }
      const urlObject = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = urlObject;
      link.download = name;
      document.body.appendChild(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(urlObject), 4000);
      report(
        { status: 'completed', bytes_done: done || totalHeader, bytes_total: totalHeader || done },
        true,
      );
      setFileMessage(`已下载 ${name}`);
      showToast(`已开始下载 ${name}`, 'success', 2000);
    } catch (err) {
      if (!failureReported) {
        failureReported = true;
        report({ status: 'failed', error: err.message || '下载失败' }, true);
      }
      if (!(err instanceof ApiError && err.status === 401)) {
        setFileMessage(err.message || '下载失败', true);
        showToast(err.message || '下载失败', 'error', 5200);
      }
    }
  }

  async function deleteServerFile(name) {
    if (!window.confirm(`确定删除文件「${name}」？`)) return;
    try {
      await api(`/api/files/${encodeURIComponent(name)}`, { method: 'DELETE' });
      showToast(`已删除 ${name}`, 'info', 2200);
      await loadFiles({ silent: true });
    } catch (err) {
      if (!(err instanceof ApiError && err.status === 401)) {
        showToast(err.message || '删除文件失败', 'error', 5200);
      }
    }
  }

  function handleFileListClick(event) {
    const button = event.target.closest('[data-file-action]');
    if (!button || button.disabled) return;
    const name = button.dataset.fileName;
    const action = button.dataset.fileAction;
    if (!name) return;
    if (action === 'download') {
      downloadServerFile(name);
    } else if (action === 'delete') {
      deleteServerFile(name);
    }
  }

  // ---------------------------------------------------------------------
  // 接入指南弹窗
  // ---------------------------------------------------------------------

  function setGuideTab(tab) {
    const target = ['mcp', 'rest', 'tips'].includes(tab) ? tab : 'mcp';
    state.guideTab = target;
    document.querySelectorAll('.guide-tab').forEach((button) => {
      const active = button.dataset.tab === target;
      button.classList.toggle('is-active', active);
      button.setAttribute('aria-selected', String(active));
    });
    const map = {
      mcp: 'guideTabMcp',
      rest: 'guideTabRest',
      tips: 'guideTabTips',
    };
    Object.entries(map).forEach(([key, id]) => {
      $(id).hidden = key !== target;
    });
    const body = document.querySelector('.guide-body');
    if (body) body.scrollTop = 0;
  }

  function openGuide() {
    state.lastFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    renderGuide();
    setGuideTab(state.guideTab);
    $('guideModal').hidden = false;
    syncPageInert();
    $('guideCloseBtn').focus();
  }

  function closeGuide() {
    if ($('guideModal').hidden) return;
    $('guideModal').hidden = true;
    syncPageInert();
    if (state.lastFocus && document.contains(state.lastFocus)) {
      state.lastFocus.focus();
    }
    state.lastFocus = null;
  }

  // ---------------------------------------------------------------------
  // 启动与事件绑定
  // ---------------------------------------------------------------------

  function applyViewPreferences() {
    syncViewModeControls();
    $('timestampToggle').classList.toggle('is-active', state.showTimestamp);
    $('timestampToggle').setAttribute('aria-pressed', String(state.showTimestamp));
    $('autoscrollToggle').classList.toggle('is-active', state.autoScroll);
    $('autoscrollToggle').setAttribute('aria-pressed', String(state.autoScroll));
    $('terminalEmpty').hidden = false;
  }

  function bindEvents() {
    $('connectionForm').addEventListener('submit', handleConnectionSubmit);
    $('connExpandBtn').addEventListener('click', () => {
      state.mobileConnExpanded = true;
      updateConnectionCollapse();
    });
    $('connCollapseBtn').addEventListener('click', () => {
      state.mobileConnExpanded = false;
      updateConnectionCollapse();
    });
    $('connCollapsedDisconnectBtn').addEventListener('click', disconnectSerial);
    ['rtsctsInput', 'xonxoffInput', 'dsrdtrInput'].forEach((id) => {
      $(id).addEventListener('change', updateFlowSummary);
    });

    // 固件文件 / TFTP / HTTP 上传下载（弹窗内配置）
    $('fileOpenBtn').addEventListener('click', openFilePanel);
    $('fileModalCloseBtn').addEventListener('click', closeFilePanel);
    $('fileModal').addEventListener('click', (event) => {
      if (event.target === $('fileModal')) closeFilePanel();
    });
    $('fileTransferLogBtn').addEventListener('click', openTransferLog);
    $('transferLogCloseBtn').addEventListener('click', closeTransferLog);
    $('transferLogRefreshBtn').addEventListener('click', () => {
      loadFiles({ silent: true })
        .then(() => renderTransferLogIfOpen())
        .catch(() => {});
    });
    $('transferLogModal').addEventListener('click', (event) => {
      if (event.target === $('transferLogModal')) closeTransferLog();
    });
    $('fileDirApplyBtn').addEventListener('click', () => applyFileDirectory());
    $('fileDirInput').addEventListener('keydown', (event) => {
      if (event.key === 'Enter') {
        event.preventDefault();
        applyFileDirectory();
      }
    });
    $('fileFilterCard').addEventListener('click', handleUploadFilterClick);
    $('fileAllowAllToggle').addEventListener('click', toggleAllowAllUploads);
    $('fileExtResetBtn').addEventListener('click', resetUploadExtensions);
    $('fileUploadBtn').addEventListener('click', () => $('fileInput').click());
    $('fileInput').addEventListener('change', () => uploadSelectedFiles($('fileInput').files));
    $('fileRefreshBtn').addEventListener('click', () => loadFiles().catch(() => {}));
    $('fileList').addEventListener('click', handleFileListClick);

    $('dtrToggle').addEventListener('click', () => toggleSignal('dtr'));
    $('rtsToggle').addEventListener('click', () => toggleSignal('rts'));

    $('viewTerminalBtn').addEventListener('click', () => setViewMode('terminal'));
    $('viewLogBtn').addEventListener('click', () => setViewMode('log'));
    $('viewHexBtn').addEventListener('click', () => setViewMode('hex'));
    $('timestampToggle').addEventListener('click', () => setShowTimestamp(!state.showTimestamp));
    $('autoscrollToggle').addEventListener('click', () => setAutoScroll(!state.autoScroll));
    $('pauseBtn').addEventListener('click', () => setPaused(!state.paused));
    $('resumeBtn').addEventListener('click', () => setPaused(false));
    $('clearBtn').addEventListener('click', clearTerminal);
    $('copyBtn').addEventListener('click', copyTerminal);
    $('exportBtn').addEventListener('click', exportLog);
    $('terminal').addEventListener('scroll', handleTerminalScroll, { passive: true });
    $('terminal').addEventListener('mousedown', focusTerminalForInput);
    $('terminal').addEventListener('keydown', handleTerminalKeydown);
    $('terminal').addEventListener('paste', handleTerminalPaste);
    $('terminal').addEventListener('compositionstart', handleTerminalCompositionStart);
    $('terminal').addEventListener('compositionend', handleTerminalCompositionEnd);
    $('terminal').addEventListener('focus', () => $('terminalInputHint').classList.add('is-active'));
    $('terminal').addEventListener('blur', () => $('terminalInputHint').classList.remove('is-active'));
    $('scrollBottomBtn').addEventListener('click', jumpTerminalToBottom);
    $('searchInput').addEventListener('input', handleSearchInput);
    $('searchClearBtn').addEventListener('click', clearSearch);
    $('searchInput').addEventListener('keydown', (event) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        clearSearch();
      }
    });
    document.querySelectorAll('#directionFilter .seg-btn').forEach((button) => {
      button.addEventListener('click', () => setDirectionFilter(button.dataset.direction));
    });

    $('formatTextBtn').addEventListener('click', () => setSendFormat('text'));
    $('formatHexBtn').addEventListener('click', () => setSendFormat('hex'));
    $('lineEndingSelect').addEventListener('change', handleLineEndingChange);
    $('sendBtn').addEventListener('click', sendCurrent);
    $('sendInput').addEventListener('input', () => {
      updateComposerPreview();
      autoGrowInput();
    });
    $('sendInput').addEventListener('keydown', handleComposerKeydown);

    $('quickChips').addEventListener('click', handleQuickClick);
    $('quickChips').addEventListener('mouseover', handleQuickChipsMouseOver);
    $('quickChips').addEventListener('mouseout', handleQuickChipsMouseOut);
    $('quickChips').addEventListener('focusin', handleQuickChipsFocusIn);
    $('quickChips').addEventListener('focusout', handleQuickChipsFocusOut);
    $('quickChips').addEventListener('pointerdown', hideQuickTooltip);
    window.addEventListener('scroll', handleQuickTooltipViewportChange, true);
    window.addEventListener('resize', handleQuickTooltipViewportChange);
    $('addQuickBtn').addEventListener('click', () => openQuickForm());
    $('quickCancel').addEventListener('click', () => {
      closeQuickForm();
      $('addQuickBtn').focus();
    });
    $('quickForm').addEventListener('submit', handleQuickSubmit);
    $('quickFormatSelect').addEventListener('change', handleQuickFormatChange);
    $('quickInput').addEventListener('keydown', (event) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        closeQuickForm();
        $('addQuickBtn').focus();
      }
    });

    $('composerToggleBtn').addEventListener('click', () => {
      setComposerOpen($('composerBox').hidden);
    });

    // 周期发送：快捷指令小按钮开始/停止；工具栏徽标点击停止
    $('automationBadge').addEventListener('click', () => {
      if (state.periodic.running) stopPeriodic();
    });

    $('mcpUrlSelect').addEventListener('change', (event) => {
      state.mcpUrl = event.target.value;
      renderMcpSnippet();
      renderGuide();
    });
    $('mcpModeSelect').addEventListener('change', syncMcpModeView);

    $('themeBtn').addEventListener('click', cycleTheme);
    $('guideBtnTop').addEventListener('click', openGuide);
    $('guideCloseBtn').addEventListener('click', closeGuide);
    $('guideModal').addEventListener('click', (event) => {
      if (event.target === $('guideModal')) closeGuide();
    });
    $('copyCloseBtn').addEventListener('click', closeCopyModal);
    $('copyModal').addEventListener('click', (event) => {
      if (event.target === $('copyModal')) closeCopyModal();
    });
    document.querySelectorAll('.guide-tab').forEach((button) => {
      button.addEventListener('click', () => setGuideTab(button.dataset.tab));
    });

    $('authForm').addEventListener('submit', handleAuthSubmit);
    $('authInput').addEventListener('input', () => {
      if ($('authError').textContent) setAuthError('');
    });

    document.addEventListener('click', handleCopyClick);
    document.addEventListener('keydown', (event) => {
      if (event.key === 'Escape') hideQuickTooltip();
      if (event.key !== 'Escape') return;
      if (!$('copyModal').hidden) closeCopyModal();
      else if (!$('transferLogModal').hidden) closeTransferLog();
      else if (!$('fileModal').hidden) closeFilePanel();
      else if (!$('guideModal').hidden) closeGuide();
    });

    document.addEventListener('visibilitychange', () => {
      if (!document.hidden && state.ready && state.wsConnected && !state.authModalOpen) {
        refreshStatusQuiet();
      }
    });
  }

  function showBootError(error) {
    setLiveState('offline', '无法连接后端服务');
    showToast(`无法连接后端服务：${error && error.message ? error.message : '未知错误'}`, 'error', 6000);
  }

  async function boot() {
    let health;
    try {
      const response = await fetch('/api/health', { cache: 'no-store' });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      health = await response.json();
    } catch (error) {
      showBootError(error);
      return;
    }
    state.authRequired = Boolean(health.auth_required);
    if (health.version) $('versionLabel').textContent = `v${health.version}`;

    if (state.authRequired && !state.apiKey) {
      showAuthModal('');
      return;
    }

    try {
      await loadServerData();
    } catch (error) {
      if (error instanceof ApiError && error.status === 401) {
        if (!state.authModalOpen) {
          clearStoredApiKey();
          state.apiKey = '';
          showAuthModal('保存的访问密钥已失效，请重新输入');
        }
        return;
      }
      showBootError(error);
      return;
    }
    startRealtime();
  }

  function init() {
    setupComboboxes();
    loadPreferences();
    setupTheme();
    setupMobileConnection();
    applyConfigToForm();
    applyViewPreferences();
    renderQuickCommands();
    $('lineEndingSelect').value = state.lineEnding;
    setSendFormat(state.sendFormat, { persist: false });
    updateAutomationBadge();
    updateComposerPreview();
    autoGrowInput();
    setGuideTab(state.guideTab);
    renderTerminal();
    bindEvents();
    if (window.matchMedia && window.matchMedia('(pointer: coarse)').matches) {
      setComposerOpen(true, { focus: false });
    }

    setInterval(() => {
      if (state.ready && state.wsConnected && !document.hidden && !state.authModalOpen) {
        refreshStatusQuiet();
      }
    }, 3000);

    boot();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
