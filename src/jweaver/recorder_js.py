"""注入网页的录制脚本。

设计要点：
- 每个事件一发生就通过 ``window.__jweaverReport`` 送回 jweaver；网页里只留一份极短的
  待发队列（最多 100 条），全程不写 localStorage——网站自己的脚本读不到录制内容。
- 密码类输入只记录「输入过」，内容一律打码。
- ``window.__jweaver.stop()`` 把自己完整卸载：移除监听、恢复 window.open、删掉指示器。
"""

RECORDER_JS = r"""
(() => {
  if (window.__jweaver) return;

  const BIND = '__jweaverReport';
  // 名称命中这些关键词的输入框一律打码（宁多勿少）
  const SENSITIVE = /pass|pwd|secret|token|card|cvv|otp|密码|口令|验证码/i;
  const MASK = '******';
  const INPUT_DELAY = 600;          // 连续敲键盘合并成一条，停手 600ms 后落盘
  const INDICATOR_ID = '__jweaver_indicator';

  const J = (window.__jweaver = {
    active: true,
    n: 0,                            // 本页面内的事件序号（用于发现丢件）
    pending: [],
    handlers: [],
    timers: new Set(),
    inputs: new Map(),
  });

  // ---------- 送达 ----------
  function send(raw) {
    if (typeof window[BIND] === 'function') {
      try {
        const p = window[BIND](raw);
        if (p && typeof p.catch === 'function') p.catch(() => {});
        return true;
      } catch (e) { /* 通道暂不可用，稍后补送 */ }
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
  // 通道短暂不可用时定期补送，保证不丢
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

  // ---------- 元素描述 ----------
  function compact(o) {
    for (const k of Object.keys(o)) {
      if (k === 'value') continue;   // 空值要保留：它表示「用户把输入框清空了」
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
    if (el.labels && el.labels.length) return clip(el.labels[0].innerText, 60);
    for (let p = el.parentElement, i = 0; p && i < 3; p = p.parentElement, i++) {
      if (p.tagName === 'LABEL') return clip(p.innerText, 60);
    }
    return '';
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
  // 能唯一定位的 CSS 选择器；生成不了返回空串（此时用 path 兜底）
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
  // 结构路径：从最近的唯一祖先往下数，兜底用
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
      if (a.name === 'value') continue;   // 值单独记录（可打码），属性表里不泄露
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

  // ---------- 取值（含打码） ----------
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

  // ---------- 输入合并：连续敲键盘只落一条，值没变不重复落 ----------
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
    // 复选框 / 单选框 / 下拉框 / 文件选择：勾选与选中状态由 change 事件记录，这里不重复
    const type = String(el.type || '').toLowerCase();
    if (type === 'checkbox' || type === 'radio' || type === 'file' || el.tagName === 'SELECT') return;
    let st = J.inputs.get(el);
    if (!st) { st = { last: undefined, trusted: true, timer: null }; J.inputs.set(el, st); }
    if (e.isTrusted) st.trusted = true;
    else if (st.timer === null) st.trusted = false;   // 新的一段由网页脚本触发
    dropTimer(st.timer);
    st.timer = later(() => flushInput(el, st), INPUT_DELAY);
  }

  // ---------- 事件监听（capture 阶段，先于网页自己的处理） ----------
  function targetOf(e) {
    const p = e.composedPath ? e.composedPath() : [];
    return p && p.length && p[0].nodeType === 1 ? p[0] : e.target;
  }
  function onPointer(e, type) {
    if (!J.active) return;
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

  // 弹出窗口：记下触发元素和目标地址
  const origOpen = window.open;
  window.open = function () {
    if (J.active) {
      try {
        report('popup', {
          el: describe(document.activeElement),
          url: String(arguments[0] == null ? '' : arguments[0]).slice(0, 500),
        });
      } catch (err) { /* 记录失败不影响网页 */ }
    }
    return origOpen.apply(this, arguments);
  };

  // ---------- 指示器（只在顶层页面显示） ----------
  function showIndicator() {
    if (window !== window.top) return;
    if (!document.body) {
      document.addEventListener('DOMContentLoaded', showIndicator, { once: true });
      return;
    }
    let d = document.getElementById(INDICATOR_ID);
    if (!d) {
      d = document.createElement('div');
      d.id = INDICATOR_ID;
      d.setAttribute('style',
        'position:fixed;top:12px;right:12px;z-index:2147483647;background:#111;color:#fff;' +
        'padding:5px 12px;border-radius:999px;font:12px/1.5 -apple-system,BlinkMacSystemFont,sans-serif;' +
        'box-shadow:0 2px 10px rgba(0,0,0,.3);pointer-events:none;user-select:none;' +
        'display:flex;align-items:center;gap:6px');
      const dot = document.createElement('span');
      dot.setAttribute('style', 'width:8px;height:8px;border-radius:50%;background:#ff4d4f');
      d.appendChild(dot);
      d.appendChild(document.createTextNode('\u5f55\u5236\u4e2d'));   // 录制中
      document.body.appendChild(d);
      try {
        dot.animate([{ opacity: 1 }, { opacity: 0.2 }, { opacity: 1 }], { duration: 1200, iterations: Infinity });
      } catch (err) { /* 老浏览器不闪也罢 */ }
    }
    d.style.display = 'flex';
  }
  J.setIndicator = function (show) {
    const d = document.getElementById(INDICATOR_ID);
    if (!d) { if (show) showIndicator(); return; }
    d.style.display = show ? 'flex' : 'none';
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

  // 本文档开始执行（整页跳转后的新文档也会发一条）
  const announce = () => report('page_enter', { title: clip(document.title, 120), referrer: document.referrer || '' });
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', announce, { once: true });
  } else {
    announce();
  }
  showIndicator();

  // ---------- 卸载 ----------
  J.stop = function () {
    J.active = false;
    for (const [target, type, fn, opts] of J.handlers) target.removeEventListener(type, fn, opts);
    J.handlers = [];
    for (const id of Array.from(J.timers)) clearTimeout(id);
    J.timers.clear();
    clearInterval(flushTimer);
    if (window.open === J.openHack) window.open = origOpen;
    const d = document.getElementById(INDICATOR_ID);
    if (d) d.remove();
    try { delete window.__jweaver; } catch (e) { window.__jweaver = undefined; }
  };
  J.openHack = window.open;
})();
"""
