const fs = require('fs');

class Element {
  constructor(tag) {
    this.tagName = tag.toUpperCase();
    this.nodeType = 1;
    this.children = [];
    this.attributes = {};
    this.style = {};
    this.listeners = {};
    this.innerText = '';
    this.textContent = '';
    this.id = '';
    this.parentElement = null;
    this.type = '';
    this.value = '';
  }
  setAttribute(name, value) { this.attributes[name] = String(value); }
  getAttribute(name) { return this.attributes[name] ?? null; }
  hasAttribute(name) { return name in this.attributes; }
  removeAttribute(name) { delete this.attributes[name]; }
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
  closest(selector) {
    let current = this;
    while (current) {
      if (selector === '#' + current.id) return current;
      if (selector === '[data-jweaver-ui]' && current.attributes['data-jweaver-ui']) return current;
      current = current.parentElement;
    }
    return null;
  }
  getRootNode() { return document; }
  getBoundingClientRect() { return { x: 0, y: 0, width: 0, height: 0 }; }
  get className() { return this.attributes.class || ''; }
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

const captured = [];
global.__jweaverReport = (raw) => {
  captured.push(JSON.parse(raw));
  return Promise.resolve();
};
const commands = [];
global.__jweaverCommand = (raw) => {
  commands.push(JSON.parse(raw));
  return Promise.resolve();
};

const source = fs.readFileSync(process.argv[2], 'utf8');
if (process.argv[3]) {
  (0, eval)(fs.readFileSync(process.argv[3], 'utf8'));
}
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

if (process.argv[3]) {
  const findButton = (root, text) => {
    const walk = (node) => {
      for (const child of node.children || []) {
        if (child.tagName === 'BUTTON' && child.textContent === text) return child;
        const found = walk(child);
        if (found) return found;
      }
      return null;
    };
    return walk(root);
  };

  const idle = document.getElementById('__jweaver_idle');
  if (!idle) throw new Error('idle button was not created');
  const idleButton = findButton(idle, '● 录制');
  if (!idleButton) throw new Error('idle button text was wrong');
  const beforeStart = commands.length;
  document.dispatch('click', { target: idleButton, composedPath: () => [idleButton], preventDefault() {}, stopPropagation() {} });
  idleButton.dispatch('click', { preventDefault() {}, stopPropagation() {} });
  if (commands.slice(beforeStart).filter((item) => item.cmd === 'start').length !== 1) {
    throw new Error('start command was not sent');
  }
  console.log('IDLE_START_OK');

  if (idle.style.display !== 'none') throw new Error('idle button was not hidden while recording');
  const stop = findButton(box, '停止');
  if (!stop) throw new Error('stop button was not created');
  const beforeStop = commands.length;
  document.dispatch('click', { target: stop, composedPath: () => [stop], preventDefault() {}, stopPropagation() {} });
  stop.dispatch('click', { preventDefault() {}, stopPropagation() {} });
  if (commands.slice(beforeStop).filter((item) => item.cmd === 'stop').length !== 1) {
    throw new Error('stop command was not sent');
  }
  console.log('STOP_OK');

  window.__jweaverResident.showResult({ events: 13, steps: 8, checkpoints: 1, timeline: '/tmp/timeline.md' });
  const result = document.getElementById('__jweaver_result');
  if (!result) throw new Error('result was not shown');
  const generate = findButton(result, '生成脚本');
  if (!generate) throw new Error('generate button was not created');
  const beforeGenerate = commands.length;
  document.dispatch('click', { target: generate, composedPath: () => [generate], preventDefault() {}, stopPropagation() {} });
  generate.dispatch('click', { preventDefault() {}, stopPropagation() {} });
  if (commands.slice(beforeGenerate).filter((item) => item.cmd === 'generate').length !== 1) {
    throw new Error('generate command was not sent');
  }
  console.log('GENERATE_OK');

  if (captured.some((event) => event.type === 'click')) {
    throw new Error('jweaver UI click was recorded as a page click');
  }
  console.log('UI_CLICKS_NOT_RECORDED');
  console.log('RESIDENT_OK');
}

process.exit(0);
