
RECORDER_JS = r"""
(() => {
  if (window.__jweaver) return;

  const BIND = '__jweaverReport';
  const COMMAND = '__jweaverCommand';
  const SENSITIVE = /pass|pwd|secret|token|card|cvv|otp|密码|口令|验证码/i;
  const MASK = '******';
  const UI_ID = '__jweaver_ui';
  const CHECKPOINT_REQUEST = 'checkpoint_request';
  const INPUT_DELAY = 600;

  const J = (window.__jweaver = {
    active: true,
    n: 0,
    pending: [],
    handlers: [],
    timers: new Set(),
    inputs: new Map(),
  });

  function send(raw) {
    if (typeof window[BIND] === 'function') {
      try {
        const p = window[BIND](raw);
        if (p && typeof p.catch === 'function') p.catch(() => {});
        return true;
      } catch (e) {}
    }
    if (J.pending.length < 100) J.pending.push(raw);
    return false;
  }
  function report(type, data) {
    J.n += 1;
    send(JSON.stringify(compact(Object.assign(
      { v: 1, n: J.n, t: Date.now(), type, top: window === window.top, href: location.href },
      data || {}))));
  }
  const flushTimer = setInterval(() => {
    if (!J.pending.length || typeof window[BIND] !== 'function') return;
    const items = J.pending;
    J.pending = [];
    for (let i = 0; i < items.length; i++) {
      if (!send(items[i])) {
        for (let k = i + 1; k < items.length; k++) J.pending.push(items[k]);
        break;
      }
    }
  }, 250);

  function later(fn, ms) {
    const id = setTimeout(() => { J.timers.delete(id); if (J.active) fn(); }, ms);
    J.timers.add(id);
    return id;
  }
  function dropTimer(id) {
    if (id === null || id === undefined) return;
    clearTimeout(id);
    J.timers.delete(id);
  }
  function on(target, type, fn, opts) {
    target.addEventListener(type, fn, opts);
    J.handlers.push([target, type, fn, opts]);
  }

  function compact(o) {
    for (const k of Object.keys(o)) {
      if (k === 'value') continue;
      const v = o[k];
      if (v === undefined || v === null || v === '' || (Array.isArray(v) && !v.length)) delete o[k];
    }
    return o;
  }
  function clip(s, n) {
    s = String(s == null ? '' : s).replace(/\s+/g, ' ').trim();
    return s.length > n ? s.slice(0, n) + '...' : s;
  }
  function textOf(el) {
    return clip(el.innerText != null ? el.innerText : el.textContent, 80);
  }
  function labelOf(el) {
    let label = null;
    if (el.labels && el.labels.length) label = el.labels[0];
    if (!label) {
      for (let p = el.parentElement, i = 0; p && i < 3; p = p.parentElement, i++) {
        if (p.tagName === 'LABEL') { label = p; break; }
      }
    }
    if (!label) return '';
    if (el.tagName === 'SELECT') {
      const clone = label.cloneNode(true);
      clone.querySelectorAll('select').forEach((node) => node.remove());
      return clip(clone.textContent || '', 60);
    }
    return clip(label.innerText != null ? label.innerText : label.textContent, 60);
  }
  function roleOf(el) {
    const explicit = el.getAttribute('role');
    if (explicit) return explicit.trim().split(/\s+/)[0];
    const tag = el.tagName.toLowerCase();
    const type = String(el.type || '').toLowerCase();
    if (tag === 'a' && el.hasAttribute('href')) return 'link';
    if (tag === 'button' || tag === 'summary') return 'button';
    if (tag === 'input') {
      if (/^(button|submit|reset|image)$/.test(type)) return 'button';
      return {
        checkbox: 'checkbox', radio: 'radio', range: 'slider', number: 'spinbutton',
        search: 'searchbox', email: 'textbox', tel: 'textbox', url: 'textbox',
        text: 'textbox', date: 'textbox', time: 'textbox', 'datetime-local': 'textbox',
      }[type] || '';
    }
    if (tag === 'textarea') return 'textbox';
    if (tag === 'select') return el.multiple || el.size > 1 ? 'listbox' : 'combobox';
    if (tag === 'img') return 'img';
    if (tag === 'option') return 'option';
    if (/^h[1-6]$/.test(tag)) return 'heading';
    if (el.isContentEditable) return 'textbox';
    return '';
  }
  function rootOf(el) { return el.getRootNode ? el.getRootNode() : document; }
  function unique(sel, el) {
    try {
      const all = rootOf(el).querySelectorAll(sel);
      return all.length === 1 && all[0] === el;
    } catch (e) { return false; }
  }
  function attrSel(el, attr, prefix) {
    const v = el.getAttribute(attr);
    if (!v || v.length > 120) return '';
    const escaped = v.replace(/\\/g, '\\\\').replace(/"/g, '\\"');
    const sel = prefix + '[' + attr + '="' + escaped + '"]';
    return unique(sel, el) ? sel : '';
  }
  function cssFor(el) {
    const tag = el.tagName.toLowerCase();
    const prefixed = tag === 'div' || tag === 'span' ? '' : tag;
    if (el.id && !/\s/.test(el.id)) {
      const s = '#' + CSS.escape(el.id);
      if (unique(s, el)) return s;
    }
    for (const a of ['data-testid', 'data-test-id', 'data-test']) {
      const s = attrSel(el, a, prefixed);
      if (s) return s;
    }
    let s = attrSel(el, 'name', prefixed || tag);
    if (s) return s;
    if (typeof el.className === 'string') {
      for (const c of el.className.trim().split(/\s+/)) {
        if (!c) continue;
        s = prefixed + '.' + CSS.escape(c);
        if (unique(s, el)) return s;
      }
    }
    for (const a of ['aria-label', 'placeholder', 'title', 'href', 'alt', 'value']) {
      s = attrSel(el, a, prefixed || tag);
      if (s) return s;
    }
    return '';
  }
  function pathOf(el) {
    const parts = [];
    let cur = el;
    while (cur && cur.nodeType === 1) {
      const root = cur.getRootNode ? cur.getRootNode() : null;
      const parent = cur.parentElement || (root && root.host) || null;
      if (cur.id && !/\s/.test(cur.id)) {
        const s = '#' + CSS.escape(cur.id);
        if (unique(s, cur)) { parts.unshift(s); break; }
      }
      let part = cur.tagName.toLowerCase();
      if (parent) {
        let n = 1;
        for (let sib = cur.previousElementSibling; sib; sib = sib.previousElementSibling) {
          if (sib.tagName === cur.tagName) n++;
        }
        part += ':nth-of-type(' + n + ')';
      }
      parts.unshift(part);
      cur = parent;
    }
    return parts.join(' > ');
  }
  function describe(el) {
    if (!el || el.nodeType !== 1) {
      return { tag: el && el.nodeName ? String(el.nodeName).toLowerCase() : '' };
    }
    const attrs = {};
    for (const a of el.attributes) {
      if (a.name === 'value') continue;
      attrs[a.name] = a.value.length > 300 ? a.value.slice(0, 300) + '...' : a.value;
    }
    const r = el.getBoundingClientRect();
    return compact({
      tag: el.tagName.toLowerCase(),
      id: el.id || '',
      name: (el.name != null ? String(el.name) : '') || el.getAttribute('name') || '',
      type: el.type ? String(el.type).toLowerCase() : '',
      role: roleOf(el),
      text: textOf(el),
      ariaLabel: clip(el.getAttribute('aria-label'), 60),
      label: labelOf(el),
      placeholder: el.getAttribute('placeholder') || '',
      title: el.getAttribute('title') || '',
      href: el.href || '',
      path: pathOf(el),
      css: cssFor(el),
      rect: {
        x: Math.round(r.x), y: Math.round(r.y),
        width: Math.round(r.width), height: Math.round(r.height),
      },
      attrs,
    });
  }

  function isSensitive(el) {
    if (el.hasAttribute && (el.hasAttribute('data-jweaver-sensitive') || el.hasAttribute('data-sensitive'))) {
      return true;
    }
    if (String(el.type || '').toLowerCase() === 'password') return true;
    const hints = [el.name, el.id, el.getAttribute('autocomplete'), el.getAttribute('aria-label'), labelOf(el)]
      .join(' ');
    return SENSITIVE.test(hints);
  }
  function valueOf(el) {
    const masked = isSensitive(el);
    let value = el.isContentEditable ? (el.innerText || '')
      : (el.value != null ? String(el.value) : '');
    if (value.length > 1000) value = value.slice(0, 1000) + '...';
    return { value: masked ? MASK : value, masked: masked || undefined };
  }

  function flushInput(el, st) {
    st = st || J.inputs.get(el);
    if (!st || st.timer === null) return;
    dropTimer(st.timer);
    st.timer = null;
    const v = valueOf(el);
    if (!v.masked && st.last === v.value) return;
    st.last = v.value;
    report('input', { el: describe(el), value: v.value, masked: v.masked, trusted: st.trusted });
  }
  function flushAll() {
    for (const el of Array.from(J.inputs.keys())) flushInput(el);
  }
  function onInput(e) {
    if (!J.active) return;
    const el = e.target;
    if (!el || el.nodeType !== 1) return;
    const type = String(el.type || '').toLowerCase();
    if (type === 'checkbox' || type === 'radio' || type === 'file' || el.tagName === 'SELECT') return;
    let st = J.inputs.get(el);
    if (!st) { st = { last: undefined, trusted: true, timer: null }; J.inputs.set(el, st); }
    if (e.isTrusted) st.trusted = true;
    else if (st.timer === null) st.trusted = false;
    dropTimer(st.timer);
    st.timer = later(() => flushInput(el, st), INPUT_DELAY);
  }

  function targetOf(e) {
    const p = e.composedPath ? e.composedPath() : [];
    return p && p.length && p[0].nodeType === 1 ? p[0] : e.target;
  }
  function isUiEvent(e) {
    const el = targetOf(e);
    return !!(el && el.closest && el.closest('[data-jweaver-ui]'));
  }
  function onPointer(e, type) {
    if (!J.active) return;
    if (isUiEvent(e)) return;
    flushAll();
    report(type, {
      el: describe(targetOf(e)),
      button: e.button,
      clicks: e.detail || 1,
      mods: [e.altKey && 'alt', e.ctrlKey && 'ctrl', e.metaKey && 'meta', e.shiftKey && 'shift']
        .filter(Boolean),
      trusted: e.isTrusted,
    });
  }
  function onChange(e) {
    if (!J.active) return;
    const el = e.target;
    if (!el || el.nodeType !== 1) return;
    flushAll();
    const tag = el.tagName.toLowerCase();
    const type = String(el.type || '').toLowerCase();
    const data = { el: describe(el), trusted: e.isTrusted };
    if (tag === 'select') {
      const opt = el.selectedOptions && el.selectedOptions[0];
      data.value = String(el.value == null ? '' : el.value);
      data.selectedText = opt ? clip(opt.innerText, 60) : '';
    } else if (type === 'checkbox' || type === 'radio') {
      data.checked = !!el.checked;
      data.value = String(el.value == null ? '' : el.value).slice(0, 200);
    } else if (type === 'file') {
      data.files = Array.prototype.map.call(el.files || [], (f) => f.name).slice(0, 20);
    } else {
      Object.assign(data, valueOf(el));
    }
    report('change', compact(data));
  }
  function onKeydown(e) {
    if (!J.active) return;
    if (isUiEvent(e)) return;
    if (e.key !== 'Enter' && e.key !== 'Escape') return;
    const el = e.target;
    flushAll();
    const data = { el: describe(el), trusted: e.isTrusted };
    if (e.key === 'Enter' && el && (el.value !== undefined || el.isContentEditable)) Object.assign(data, valueOf(el));
    report(e.key === 'Enter' ? 'enter' : 'escape', compact(data));
  }
  function onSubmit(e) {
    if (!J.active) return;
    flushAll();
    report('submit', {
      el: describe(e.target),
      action: clip(e.target.action || '', 300),
      method: String(e.target.method || 'get').toLowerCase(),
      trusted: e.isTrusted,
    });
  }
  function onPaste(e) {
    if (!J.active) return;
    const text = e.clipboardData && e.clipboardData.getData ? (e.clipboardData.getData('text') || '') : '';
    report('paste', { el: describe(e.target), chars: text.length, trusted: e.isTrusted });
  }

  let lastX = window.scrollX;
  let lastY = window.scrollY;
  let scrollTimer = null;
  function onScroll() {
    if (!J.active || scrollTimer !== null) return;
    scrollTimer = later(() => {
      scrollTimer = null;
      const dx = Math.abs(window.scrollX - lastX);
      const dy = Math.abs(window.scrollY - lastY);
      if (dx + dy < 100) return;
      lastX = window.scrollX;
      lastY = window.scrollY;
      report('scroll', { x: Math.round(lastX), y: Math.round(lastY) });
    }, 500);
  }

  const origOpen = window.open;
  window.open = function () {
    if (J.active) {
      try {
        report('popup', {
          el: describe(document.activeElement),
          url: String(arguments[0] == null ? '' : arguments[0]).slice(0, 500),
        });
      } catch (err) {}
    }
    return origOpen.apply(this, arguments);
  };

  function createUi() {
    if (window !== window.top) return;
    if (!document.body) {
      document.addEventListener('DOMContentLoaded', createUi, { once: true });
      return;
    }
    let box = document.getElementById(UI_ID);
    if (!box) {
      box = document.createElement('div');
      box.id = UI_ID;
      box.setAttribute('data-jweaver-ui', '1');
      box.setAttribute('style',
        'position:fixed;top:12px;right:12px;z-index:2147483647;display:flex;align-items:center;gap:6px;' +
        'background:#111;color:#fff;padding:5px 8px;border-radius:999px;' +
        'font:12px/1.5 -apple-system,BlinkMacSystemFont,sans-serif;box-shadow:0 2px 10px rgba(0,0,0,.3);' +
        'pointer-events:auto;user-select:none');
      const dot = document.createElement('span');
      dot.setAttribute('style', 'width:8px;height:8px;border-radius:50%;background:#ff4d4f');
      const label = document.createElement('span');
      label.textContent = '\u5f55\u5236\u4e2d';
      const button = document.createElement('button');
      button.type = 'button';
      button.textContent = '\u5173\u952e\u8282\u70b9';
      button.setAttribute('style',
        'pointer-events:auto;border:1px solid #fff;background:transparent;color:#fff;border-radius:999px;' +
        'padding:1px 8px;font:inherit;cursor:pointer');
      button.addEventListener('click', (e) => {
        e.preventDefault();
        e.stopPropagation();
        if (!J.active) return;
        report(CHECKPOINT_REQUEST, { href: location.href, title: document.title });
        button.textContent = '\u2713 \u5df2\u8bb0\u5f55';
        setTimeout(() => { button.textContent = '\u5173\u952e\u8282\u70b9'; }, 800);
      });
      const stop = document.createElement('button');
      stop.type = 'button';
      stop.textContent = '\u505c\u6b62';
      stop.setAttribute('style',
        'pointer-events:auto;border:1px solid #ff7875;background:transparent;color:#ff7875;border-radius:999px;' +
        'padding:1px 8px;font:inherit;cursor:pointer');
      stop.addEventListener('click', (e) => {
        e.preventDefault();
        e.stopPropagation();
        if (!J.active) return;
        if (typeof window[COMMAND] === 'function') {
          try {
            const p = window[COMMAND](JSON.stringify({ cmd: 'stop' }));
            if (p && typeof p.catch === 'function') p.catch(() => {});
          } catch (err) {}
        }
      });
      box.append(dot, label, button, stop);
      box.addEventListener('click', (e) => e.stopPropagation());
      box.addEventListener('contextmenu', (e) => e.stopPropagation());
      document.body.appendChild(box);
      if (window.__jweaverResident && window.__jweaverResident.hideIdle) {
        window.__jweaverResident.hideIdle();
      }
    }
    box.style.display = 'flex';
  }
  J.setUiVisible = function (show) {
    const box = document.getElementById(UI_ID);
    if (box) box.style.display = show ? 'flex' : 'none';
  };

  on(document, 'click', (e) => onPointer(e, 'click'), true);
  on(document, 'auxclick', (e) => onPointer(e, 'click'), true);
  on(document, 'contextmenu', (e) => onPointer(e, 'contextmenu'), true);
  on(document, 'input', onInput, true);
  on(document, 'change', onChange, true);
  on(document, 'submit', onSubmit, true);
  on(document, 'keydown', onKeydown, true);
  on(document, 'paste', onPaste, true);
  on(window, 'scroll', onScroll, true);
  on(window, 'pagehide', () => { flushAll(); report('page_leave', {}); });

  const announce = () => report('page_enter', { title: clip(document.title, 120), referrer: document.referrer || '' });
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', announce, { once: true });
  } else {
    announce();
  }
  createUi();

  J.stop = function () {
    J.active = false;
    for (const [target, type, fn, opts] of J.handlers) target.removeEventListener(type, fn, opts);
    J.handlers = [];
    for (const id of Array.from(J.timers)) clearTimeout(id);
    J.timers.clear();
    clearInterval(flushTimer);
    if (window.open === J.openHack) window.open = origOpen;
    if (window.__jweaverResident && window.__jweaverResident.showIdle) {
      window.__jweaverResident.showIdle();
    }
    const box = document.getElementById(UI_ID);
    if (box) box.remove();
    try { delete window.__jweaver; } catch (e) { window.__jweaver = undefined; }
  };
  J.openHack = window.open;
})();
"""

RESIDENT_JS = r"""
(() => {
  if (window.__jweaverResident) return;

  const BIND = '__jweaverCommand';
  const IDLE_ID = '__jweaver_idle';
  const RESULT_ID = '__jweaver_result';

  function command(payload) {
    if (typeof window[BIND] !== 'function') return;
    try {
      const p = window[BIND](JSON.stringify(payload));
      if (p && typeof p.catch === 'function') p.catch(() => {});
    } catch (e) {}
  }

  function ensureBody(fn) {
    if (!document.body) {
      document.addEventListener('DOMContentLoaded', fn, { once: true });
      return false;
    }
    return true;
  }

  function createIdle() {
    if (window !== window.top) return;
    if (!ensureBody(createIdle)) return;
    let box = document.getElementById(IDLE_ID);
    if (!box) {
      box = document.createElement('div');
      box.id = IDLE_ID;
      box.setAttribute('data-jweaver-ui', '1');
      box.setAttribute('style',
        'position:fixed;top:12px;right:12px;z-index:2147483647;display:flex;align-items:center;' +
        'background:rgba(17,17,17,.72);color:#fff;padding:4px 10px;border-radius:999px;' +
        'font:12px/1.5 -apple-system,BlinkMacSystemFont,sans-serif;box-shadow:0 2px 10px rgba(0,0,0,.25);' +
        'opacity:.45;transition:opacity .15s;user-select:none;cursor:pointer');
      box.addEventListener('mouseenter', () => { box.style.opacity = '1'; });
      box.addEventListener('mouseleave', () => { box.style.opacity = '.45'; });
      const button = document.createElement('button');
      button.type = 'button';
      button.textContent = '\u25cf \u5f55\u5236';
      button.setAttribute('style',
        'border:0;background:transparent;color:#fff;font:inherit;padding:0;cursor:pointer');
      button.addEventListener('click', (e) => {
        e.preventDefault();
        e.stopPropagation();
        command({ cmd: 'start' });
      });
      box.addEventListener('click', (e) => {
        e.preventDefault();
        e.stopPropagation();
        command({ cmd: 'start' });
      });
      box.addEventListener('contextmenu', (e) => e.stopPropagation());
      box.appendChild(button);
      document.body.appendChild(box);
    }
    box.style.display = 'flex';
    if (window.__jweaver && window.__jweaver.active) box.style.display = 'none';
  }

  function removeResult() {
    const box = document.getElementById(RESULT_ID);
    if (box) box.remove();
  }

  function button(text, action) {
    const el = document.createElement('button');
    el.type = 'button';
    el.textContent = text;
    el.setAttribute('style',
      'border:1px solid rgba(255,255,255,.65);background:transparent;color:#fff;border-radius:999px;' +
      'padding:1px 8px;font:inherit;cursor:pointer');
    el.addEventListener('click', (e) => {
      e.preventDefault();
      e.stopPropagation();
      action();
    });
    return el;
  }

  function showResult(result) {
    if (window !== window.top) return;
    if (!ensureBody(() => showResult(result))) return;
    removeResult();
    const box = document.createElement('div');
    box.id = RESULT_ID;
    box.setAttribute('data-jweaver-ui', '1');
    box.setAttribute('style',
      'position:fixed;top:48px;right:12px;z-index:2147483647;display:flex;flex-direction:column;gap:5px;' +
      'background:rgba(17,17,17,.92);color:#fff;padding:8px 10px;border-radius:10px;' +
      'font:12px/1.5 -apple-system,BlinkMacSystemFont,sans-serif;box-shadow:0 2px 12px rgba(0,0,0,.3);' +
      'max-width:min(420px,calc(100vw - 24px));user-select:none');
    box.addEventListener('click', (e) => e.stopPropagation());
    box.addEventListener('contextmenu', (e) => e.stopPropagation());
    const info = document.createElement('div');
    info.textContent = '\u5df2\u4fdd\u5b58 ' + (result.steps || result.events || 0) + ' \u6b65 \u00b7 ' +
      (result.checkpoints || 0) + ' \u4e2a\u5173\u952e\u8282\u70b9';
    box.appendChild(info);
    const actions = document.createElement('div');
    actions.setAttribute('style', 'display:flex;gap:6px;flex-wrap:wrap');
    const generate = button('\u751f\u6210\u811a\u672c', () => {
      generate.textContent = '\u751f\u6210\u4e2d\u2026';
      command({ cmd: 'generate' });
    });
    actions.appendChild(generate);
    if (result.timeline) {
      actions.appendChild(button('\u6253\u5f00\u65f6\u95f4\u7ebf', () => command({ cmd: 'open_timeline' })));
    }
    actions.appendChild(button('\u5173\u95ed', () => command({ cmd: 'close_result' })));
    box.appendChild(actions);
    if (result.script) {
      const path = document.createElement('div');
      path.setAttribute('style', 'user-select:text;word-break:break-all;color:#9fe3a1');
      path.textContent = result.script;
      box.appendChild(path);
    }
    if (result.timeline) {
      const path = document.createElement('div');
      path.setAttribute('style', 'user-select:text;word-break:break-all;color:#cfcfcf');
      path.textContent = result.timeline;
      box.appendChild(path);
    }
    if (result.error) {
      const error = document.createElement('div');
      error.setAttribute('style', 'color:#ff9f9f');
      error.textContent = result.error;
      box.appendChild(error);
    }
    document.body.appendChild(box);
  }

  window.__jweaverResident = {
    hideIdle() {
      const box = document.getElementById(IDLE_ID);
      if (box) box.style.display = 'none';
    },
    showIdle() {
      createIdle();
    },
    hideResult() {
      removeResult();
    },
    showResult,
    showError(message) {
      showResult({ events: 0, checkpoints: 0, error: String(message || '') });
    },
  };

  createIdle();
  if (window.__jweaver && window.__jweaver.active) {
    window.__jweaverResident.hideIdle();
  }
})();
"""
