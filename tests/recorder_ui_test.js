const fs = require('fs');

function matchPart(el, part) {
  if (part.startsWith('#')) return el.id === part.slice(1);
  if (part.startsWith('.')) return (el.className || '').split(/\s+/).includes(part.slice(1));
  if (part.startsWith('[')) {
    const m = /^\[\s*([\w:-]+)(?:\s*=\s*"([^"]*)")?\s*\]$/.exec(part);
    if (!m) return false;
    const value = el.getAttribute(m[1]);
    if (value === null) return false;
    return m[2] === undefined || value === m[2];
  }
  return el.tagName.toLowerCase() === part.toLowerCase();
}
function matches(el, selector) {
  const m = /^([a-zA-Z][\w-]*)?((?:[#.][\w-]+|\[[^\]]+\])*)$/.exec(selector.trim());
  if (!m) return false;
  const parts = m[1] ? [m[1]] : [];
  const simple = /[#.][\w-]+|\[[^\]]+\]/g;
  let found;
  while ((found = simple.exec(m[2] || ''))) parts.push(found[0]);
  if ((m[2] || '').replace(simple, '')) return false;
  return parts.every((part) => matchPart(el, part));
}

class Element {
  constructor(tag) {
    this.tagName = tag.toUpperCase();
    this.nodeType = 1;
    this.children = [];
    this.attributes = [];
    this.style = {};
    this.listeners = {};
    this.innerText = '';
    this.textContent = '';
    this.id = '';
    this.parentElement = null;
    this.type = '';
    this.value = '';
  }
  getAttribute(name) { const a = this.attributes.find((item) => item.name === name); return a ? a.value : null; }
  setAttribute(name, value) {
    const a = this.attributes.find((item) => item.name === name);
    if (a) a.value = String(value); else this.attributes.push({ name, value: String(value) });
  }
  hasAttribute(name) { return this.attributes.some((item) => item.name === name); }
  removeAttribute(name) { this.attributes = this.attributes.filter((item) => item.name !== name); }
  get className() { return this.getAttribute('class') || ''; }
  get previousElementSibling() {
    if (!this.parentElement) return null;
    const list = this.parentElement.children;
    return list[list.indexOf(this) - 1] || null;
  }
  append(...nodes) { for (const node of nodes) this.appendChild(node); }
  appendChild(node) { this.children.push(node); node.parentElement = this; return node; }
  remove() {
    if (this.parentElement) {
      this.parentElement.children = this.parentElement.children.filter((child) => child !== this);
    }
  }
  addEventListener(type, handler) { (this.listeners[type] ||= []).push(handler); }
  removeEventListener(type, handler) {
    this.listeners[type] = (this.listeners[type] || []).filter((item) => item !== handler);
  }
  dispatch(type, event = {}) {
    for (const handler of this.listeners[type] || []) handler(event);
  }
  matches(selector) { return selector.split(',').some((part) => matches(this, part)); }
  closest(selector) {
    let current = this;
    while (current) {
      if (current.matches(selector)) return current;
      current = current.parentElement;
    }
    return null;
  }
  querySelector(selector) {
    for (const child of this.children) {
      if (child.matches(selector)) return child;
      const found = child.querySelector(selector);
      if (found) return found;
    }
    return null;
  }
  getRootNode() { return document; }
  getBoundingClientRect() { return { x: 0, y: 0, width: 0, height: 0 }; }
  get isConnected() {
    let current = this;
    while (current.parentElement) current = current.parentElement;
    return current === documentBody || current === documentElement;
  }
}

const documentBody = new Element('body');
const documentElement = new Element('html');
const document = {
  readyState: 'complete',
  title: 'Test page',
  referrer: '',
  body: documentBody,
  documentElement,
  activeElement: null,
  location: { href: 'http://test/' },
  listeners: {},
  createElement: (tag) => new Element(tag),
  getElementById(id) {
    const walk = (node) => {
      for (const child of node.children) {
        if (child.id === id) return child;
        const found = walk(child);
        if (found) return found;
      }
      return null;
    };
    return walk(documentBody);
  },
  addEventListener(type, handler) { (document.listeners[type] ||= []).push(handler); },
  dispatch(type, event) { for (const handler of document.listeners[type] || []) handler(event); },
  querySelectorAll() { return []; },
};

global.window = global;
global.top = global;
global.document = document;
global.location = document.location;
global.CSS = { escape: (value) => value };
global.setInterval = () => 0;
global.clearInterval = () => {};
global.addEventListener = () => {};
let selectionText = '';
global.getSelection = () => ({ isCollapsed: !selectionText, toString: () => selectionText });

const captured = [];
global.__jweaverReport = (raw) => {
  captured.push(JSON.parse(raw));
  return Promise.resolve();
};

const source = fs.readFileSync(process.argv[2], 'utf8');
(0, eval)(source);

const box = document.getElementById('__jweaver_ui');
if (!box) throw new Error('UI was not created');
const button = box.children.find((child) => child.tagName === 'BUTTON');
if (!button) throw new Error('checkpoint button was not created');

const label = box.children.find((child) => child.tagName === 'SPAN' && child.textContent);
const before = captured.length;
document.dispatch('click', { target: label, composedPath: () => [label], preventDefault() {}, stopPropagation() {} });
document.dispatch('click', { target: button, composedPath: () => [button], preventDefault() {}, stopPropagation() {} });
const clickEvents = captured.slice(before).filter((event) => event.type === 'click');
if (clickEvents.length) throw new Error('UI click was recorded as a page click');
console.log('NO_CLICK_EVENT');

button.dispatch('click', { preventDefault() {}, stopPropagation() {} });
const checkpoint = captured[captured.length - 1];
if (checkpoint.type !== 'checkpoint_request') throw new Error('checkpoint_request was not sent');
console.log('CHECKPOINT_OK');

window.__jweaver.setUiVisible(false);
if (box.style.display !== 'none') throw new Error('UI was not hidden');
console.log('UI_HIDDEN');

function element(tag, attrs = {}, text = '') {
  const node = new Element(tag);
  for (const [name, value] of Object.entries(attrs)) node.setAttribute(name, value);
  node.innerText = text;
  node.textContent = text;
  return node;
}
function click(target, detail = 1) {
  document.dispatch('click', {
    target, composedPath: () => [target], button: 0, detail, isTrusted: true,
    preventDefault() {}, stopPropagation() {},
  });
}
function pointer(type, target, x, y) {
  document.dispatch(type, {
    target, composedPath: () => [target], button: 0, isPrimary: true, pointerId: 1,
    clientX: x, clientY: y, isTrusted: true,
  });
}

const titled = element('button', { title: '保存', 'data-testid': 'save-btn' });
const saveIcon = element('svg');
const saveUse = element('use', { href: '#icon-save' });
saveIcon.appendChild(saveUse);
titled.appendChild(saveIcon);
documentBody.appendChild(titled);
click(saveUse);

const labelled = element('button', { 'aria-label': '删除', 'data-action': 'delete-row' });
const deleteIcon = element('svg');
const deleteRect = element('rect');
deleteIcon.appendChild(deleteRect);
labelled.appendChild(deleteIcon);
documentBody.appendChild(labelled);
click(deleteRect);

const tab = element('div', { role: 'tab', id: 'tab-sql' }, 'SQL 节点');
const tabIcon = element('i', { class: 'icon-sql css-1q2w3e' });
tab.appendChild(tabIcon);
documentBody.appendChild(tab);
click(tabIcon);

const group = element('label', {}, 'Development Mode');
const groupText = element('span', {}, 'Development Mode');
const radio = element('input', { type: 'radio', name: 'mode', role: 'radio' });
group.append(groupText, radio);
documentBody.appendChild(group);
click(groupText);
click(radio);

const bare = element('div');
documentBody.appendChild(bare);
click(bare, 2);

const list = element('ul', { id: 'datasets' });
const rows = ['数据集 A', '数据集 B', '数据集 C'].map((name) => {
  const row = element('li', { 'data-id': name }, name + '\nPostgreSQL');
  const title = element('div', { class: 'name' }, name);
  const kind = element('div', { class: 'type' }, 'PostgreSQL');
  row.append(title, kind);
  list.appendChild(row);
  return { row, title, kind };
});
documentBody.appendChild(list);
click(rows[1].kind);
click(rows[2].row);
click(rows[0].title);

console.log('EVENTS ' + JSON.stringify(captured.filter((event) => event.type === 'click').map((event) => ({
  seq: event.n, t: event.t, type: event.type, el: event.el, owner: event.owner, item: event.item, clicks: event.clicks,
}))));

const beforePointer = captured.length;
const byTestId = (event) => (event.el && event.el.attrs && event.el.attrs['data-testid']) || '';

const pressNode = element('div', { 'data-testid': 'press-node' }, '按下不点击');
documentBody.appendChild(pressNode);
pointer('pointerdown', pressNode, 5, 5);
pointer('pointerup', pressNode, 5, 5);

const clickNode = element('div', { 'data-testid': 'click-node' }, '正常点击');
documentBody.appendChild(clickNode);
pointer('pointerdown', clickNode, 5, 5);
pointer('pointerup', clickNode, 5, 5);
click(clickNode);

const dragNode = element('div', { 'data-testid': 'drag-node' }, '拖动选择');
documentBody.appendChild(dragNode);
pointer('pointerdown', dragNode, 5, 5);
pointer('pointermove', dragNode, 60, 60);
pointer('pointerup', dragNode, 60, 60);

const startNode = element('div', { 'data-testid': 'start-node' }, '起点');
const endNode = element('span', { 'data-testid': 'end-node' }, '终点');
documentBody.append(startNode, endNode);
pointer('pointerdown', startNode, 5, 5);
pointer('pointerup', endNode, 5, 5);

setTimeout(() => {
  const byId = {};
  for (const event of captured.slice(beforePointer).filter((event) => event.type === 'click')) {
    (byId[byTestId(event)] ||= []).push(event);
  }
  const syntheticIds = Object.keys(byId).filter((id) => byId[id].some((event) => event.pointer === true)).sort();
  if (JSON.stringify(syntheticIds) !== JSON.stringify(['press-node', 'start-node'])) {
    throw new Error('unexpected synthetic clicks: ' + JSON.stringify(byId));
  }
  if (byId['click-node'].length !== 1 || byId['click-node'][0].pointer === true) {
    throw new Error('normal click was duplicated or missing: ' + JSON.stringify(byId['click-node']));
  }
  if (byId['drag-node'] || byId['end-node']) throw new Error('drag selection was recorded: ' + JSON.stringify(byId));
  console.log('POINTER_CLICK_OK');

  const beforeSelect = captured.length;
  const selectNode = element('div', { 'data-testid': 'select-node' }, '拖选文字');
  documentBody.appendChild(selectNode);
  pointer('pointerdown', selectNode, 5, 5);
  selectionText = '拖选的文字';
  pointer('pointerup', selectNode, 5, 5);
  setTimeout(() => {
    selectionText = '';
    const selected = captured.slice(beforeSelect).filter((event) => event.type === 'click' && byTestId(event) === 'select-node');
    if (selected.length !== 1 || selected[0].pointer !== true) throw new Error('selection press was not recorded: ' + JSON.stringify(selected));

    const beforeCancel = captured.length;
    const cancelNode = element('span', { 'data-testid': 'cancel-node' }, '取消');
    documentBody.appendChild(cancelNode);
    pointer('pointerdown', cancelNode, 7, 7);
    document.dispatch('pointercancel', {
      target: cancelNode, composedPath: () => [cancelNode], button: 0, isPrimary: true, pointerId: 1,
      clientX: 7, clientY: 7, isTrusted: true,
    });
    const cancelled = captured.slice(beforeCancel).filter((event) => event.type === 'pointer_trace');
    if (cancelled.map((event) => event.phase).join(',') !== 'down,cancel') throw new Error('cancel trace missing: ' + JSON.stringify(cancelled));
    const traces = captured.filter((event) => event.type === 'pointer_trace')
      .map(({ phase, x, y, el, connected, under, selection, click }) => ({ phase, x, y, el, connected, under, selection, click }));
    console.log('POINTER_TRACES ' + JSON.stringify(traces));
    console.log('POINTER_CANCEL_OK');
    console.log('POINTER_EVENTS ' + JSON.stringify(captured.slice(beforePointer).filter((event) => event.type === 'click').map((event) => ({
      seq: event.n, type: event.type, pointer: event.pointer, el: event.el, button: event.button, clicks: event.clicks,
    }))));
    console.log('POINTER_SELECTION_OK');
    process.exit(0);
  }, 30);
}, 30);
