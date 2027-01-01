"""The frame's side of `fv` (plugin_frames): sent as /freevideo/plugin-frame/<token>/fv-frame.js. Kept as text here, so
it ships wherever the engine's Python goes. The page's side is app/src/plugins/frames/host.ts; the two speak only over the
MessagePort the page hands over first ({fv: 'hello'}), never through window messages after that. The plugin's own code
runs in a worker the frame starts (WORKER_JS), when its files load as classic scripts, and nowhere else: its cards and
panels are views (data) the page draws. The frame only passes messages on and keeps its document's old defences."""
import json


WORKER_JS = r"""'use strict';
// FreeVideo: one plugin's page side, in a worker of its own. A worker has no document: no links made
// ahead, no navigation, no page to draw on. What a worker still has to go out with is taken away first, on the object
// that holds it; the plugin's files are loaded after that, and then importScripts goes too. All it can do is through `fv`,
// asked of FreeVideo over the port the frame passed on.
const drop = name => {
  for (let at = self; at; at = Object.getPrototypeOf(at)) {
    if (Object.prototype.hasOwnProperty.call(at, name)) try { delete at[name]; } catch (error) { /* checked below */ }
  }
};
const GONE = ['Worker', 'SharedWorker', 'caches', 'indexedDB', 'BroadcastChannel', 'WebSocketStream', 'WebTransport', 'fetchLater', 'EventSource', 'FontFace', 'fonts', 'Notification'];
for (const name of GONE) drop(name);
const peers = () => { const found = []; for (let at = self; at; at = Object.getPrototypeOf(at)) for (const name of Object.getOwnPropertyNames(at)) if (/RTC/.test(name)) found.push(name); return found; };
for (const name of peers()) drop(name);
if (self.navigator) for (let at = self.navigator; at; at = Object.getPrototypeOf(at)) if (Object.prototype.hasOwnProperty.call(at, 'storage')) try { delete at.storage; } catch (error) { /* checked below */ }
const left = [...GONE.filter(name => name in self), ...peers(), ...(self.navigator && 'storage' in self.navigator ? ['navigator.storage'] : [])];
// The frame's policy asks Trusted Types for script addresses. Made here first (the plugin can make no other policy), the
// default one passes only the plugin's listed files while they load, and nothing before or after.
const allowed = new Set();
if (self.trustedTypes && typeof self.trustedTypes.createPolicy === 'function') {
  try {
    self.trustedTypes.createPolicy('default', { createScriptURL: url => {
      if (allowed.has(String(url))) return String(url);
      throw new TypeError('only the plugin\'s own listed files');
    } });
  } catch (error) { /* one there: the check below stops it */ }
}
const loadFiles = self.importScripts.bind(self);
self.onmessage = function first(event) {
  self.onmessage = null;
  const port = event.ports[0], hello = event.data && event.data.hello;
  if (!port || !hello) return;
  port.addEventListener('message', ({ data }) => { if (data && data.t === 'ping') port.postMessage({ t: 'pong' }); });
  port.start();
  if (left.length) { port.postMessage({ t: 'stop', reason: 'setup_failed', detail: 'the worker still had ' + left.join(', ') }); return; }
  start(port, hello);
};
function makeUi() {
  // Nothing is drawn here: a view is plain data that FreeVideo draws (the page's view/ui and view/View, the same nodes).
  // Words given as {en, zh} are said in the page's language; a function in `on` stays here (describe).
  const said = value => (value && typeof value === 'object' && !Array.isArray(value) ? fv.t(value.en, value.zh) : value);
  const WORDS = ['label', 'alt', 'unit', 'aria', 'disabled'];
  const words = fields => {
    const out = Object.assign({}, fields);
    for (const key of WORDS) if (key in out && typeof out[key] !== 'boolean' && out[key] != null) out[key] = said(out[key]);
    if (out.confirm && typeof out.confirm === 'object') out.confirm = { title: out.confirm.title == null ? undefined : said(out.confirm.title),
      body: out.confirm.body == null ? undefined : said(out.confirm.body) };
    if (Array.isArray(out.options)) out.options = out.options.map(o => (o && typeof o === 'object' && !('en' in o) ? Object.assign({}, o, { label: said(o.label ?? o.value) }) : said(o)));
    return out;
  };
  const node = kind => (fields = {}) => Object.assign(words(fields), { node: kind });
  const box = kind => (children = [], fields = {}) => Object.assign({}, fields, { node: kind, children });
  return { row: box('row'), column: box('column'), heading: value => ({ node: 'heading', value: said(value) }),
    text: (value, fields = {}) => Object.assign({}, fields, { node: 'text', value: said(value) }), divider: () => ({ node: 'divider' }),
    list: (items = []) => ({ node: 'list', items }), number: node('number'), slider: node('slider'), toggle: node('toggle'), choice: node('choice'),
    field: node('field'), pick: node('pick'), image: node('image'), audio: node('audio'), video: node('video'), progress: node('progress'), button: node('button') };
}
let fv;
function start(port, hello) {
const API = hello.api, lang = String(hello.lang || 'en');
// A page in Traditional Chinese: a Simplified character and the one it becomes, in pairs, as the page's own words take them.
const pairs = [...String(hello.chars || '')], becomes = new Map(pairs.flatMap((ch, i) => (i % 2 ? [] : [[ch, pairs[i + 1] ?? ch]])));
// The plugin's views: its cards' and panels' view functions by name; what each drawn view's `on` numbers stand for, by
// the card or panel it was drawn for (a new view of it voids the numbers of the last).
const views = { card: Object.create(null), panel: Object.create(null) };
const ons = new Map();
let onCount = 0;
const cards = new Map((hello.cards || []).map(card => [card.id, card]));
const values = Object.assign(Object.create(null), hello.settings || {});
const defaults = Object.create(null);
const pending = new Map(), callbacks = new Map(), watchers = new Map(), changes = new Set();
const menuRows = { card: [], canvas: [] }, badges = [], ran = new Map();
const canvasAt = { x: 0, y: 0 };    // where the canvas menu was opened, filled at a press (its rows are asked ahead)
let asked = 0, made = 0;
const copy = value => (value === undefined ? undefined : structuredClone(value));
const say = (t, more, transfer) => port.postMessage(Object.assign({ t }, more), transfer || []);
const fault = (where, error) => say('fault', { where: String(where).slice(0, 200), message: String((error && error.message) || error).slice(0, 500) });
const call = (name, ...args) => new Promise((resolve, reject) => {
  const n = ++asked;
  pending.set(n, { resolve, reject });
  say('call', { n, name, args });
});
const later = (name, ...args) => { call(name, ...args).catch(error => fault(name, error)); };
const callback = (where, f) => {
  if (typeof f !== 'function') throw new TypeError(where + ': a function');
  const id = callbacks.size + 1;
  callbacks.set(id, { where, f });
  return { cb: id };
};
const guarded = (where, f, ...args) => {
  try {
    const value = f(...args);
    if (value && typeof value.then === 'function') value.then(undefined, error => fault(where, error));
    return value;
  } catch (error) {
    fault(where, error);
    return undefined;
  }
};
const viewOf = (given, where) => {
  if (typeof given.view === 'function') return given.view;
  throw new TypeError(typeof given.render === 'function' ? where + ': render(el) is replaced by view({card}), which returns fv.ui nodes that FreeVideo draws'
    : where + ': a view({card}) that returns fv.ui nodes');
};
const label = value => (typeof value === 'string' || (value && typeof value === 'object') ? copy(value) : String(value ?? ''));
// A view as data for the page: each function in `on` a number kept in `kept`, a canvas drawn here a bitmap (bitmaps).
const describe = (tree, kept, bitmaps, depth) => {
  if (depth > 9 || !tree || typeof tree !== 'object' || Array.isArray(tree)) return tree;
  const out = {};
  for (const key of Object.keys(tree)) {
    const value = tree[key];
    if (key === 'on') { if (typeof value === 'function') { const n = ++onCount; kept.set(n, value); out.on = n; } }
    else if ((key === 'children' || key === 'items') && Array.isArray(value)) out[key] = value.slice(0, 501).map(child => describe(child, kept, bitmaps, depth + 1));
    else if (key === 'bitmap' && value && typeof OffscreenCanvas === 'function' && value instanceof OffscreenCanvas) { out.bitmap = value.transferToImageBitmap(); bitmaps.push(out.bitmap); }
    else if (key === 'bitmap' && value && typeof ImageBitmap === 'function' && value instanceof ImageBitmap) { out.bitmap = value; }
    else if (typeof value !== 'function') out[key] = value;
  }
  return out;
};
const rowsOf = (list, where, prefix) => (Array.isArray(list) ? list : []).slice(0, 20).flatMap(row => {
  if (!row || typeof row.run !== 'function' || typeof row.id !== 'string') { fault(where, new TypeError(where + ': a row with an id, a label and run()')); return []; }
  ran.set(prefix + row.id, row.run);
  return [{ id: row.id, key: prefix + row.id, label: label(row.label), enabled: row.enabled !== false, danger: row.danger === true }];
});

port.onmessage = async ({ data }) => {
  if (!data || typeof data !== 'object') return;
  if (data.t === 'reply') {
    const waiting = pending.get(data.n);
    pending.delete(data.n);
    if (waiting) data.ok ? waiting.resolve(data.value) : waiting.reject(new Error(String(data.error)));
  } else if (data.t === 'cb') {
    const known = callbacks.get(data.cb);
    if (known) guarded(known.where, known.f, ...(Array.isArray(data.args) ? data.args : []));
  } else if (data.t === 'cards') {
    for (const card of data.changed || []) cards.set(card.id, card);
    for (const id of data.removed || []) cards.delete(id);
    const ids = [...(data.changed || []).map(card => card.id), ...(data.removed || [])];
    for (const f of changes) guarded('canvas.onChange', f, [...ids]);
  } else if (data.t === 'settings') {
    values[data.key] = data.value;
    for (const f of watchers.get(data.key) || []) guarded('settings.onChange ' + data.key, f, copy(data.value));
  } else if (data.t === 'rows') {
    // Rows of a card's or the canvas's menu, and the cards' short words: asked ahead, shown when the menu opens.
    const value = {};
    if (data.kind === 'card') {
      for (const id of data.cards || []) {
        const card = cards.get(id);
        if (!card) continue;
        value[id] = menuRows.card.flatMap((f, i) => rowsOf(guarded('menus.card', f, copy(card)), 'menus.card', 'card|' + id + '|' + i + '|'));
      }
    } else if (data.kind === 'canvas') {
      // Asked ahead with no place: the rows are given `canvasAt`, which a press fills with where the menu was opened
      // before its run is called (read at.x and at.y inside run).
      value.canvas = menuRows.canvas.flatMap((f, i) => rowsOf(guarded('menus.canvas', f, canvasAt), 'menus.canvas', 'canvas|' + i + '|'));
    } else if (data.kind === 'badge') {
      for (const id of data.cards || []) {
        const card = cards.get(id);
        if (!card) continue;
        const said = badges.map(f => guarded('cards.badge', f, copy(card))).find(text => typeof text === 'string' && text);
        value[id] = said ? said.slice(0, 24) : null;
      }
    }
    say('rows', { n: data.n, value });
  } else if (data.t === 'view') {
    // One card's or panel's view, asked by the page: what the plugin's view gives, as data (the page checks and draws it).
    const kind = data.kind === 'panel' ? 'panel' : 'card', f = views[kind][String(data.name)], cardId = typeof data.card === 'string' ? data.card : null;
    const key = kind + '|' + String(data.name) + '|' + (cardId || '');
    try {
      if (typeof f !== 'function') throw new TypeError('no ' + kind + ' ' + String(data.name));
      const card = cardId ? cards.get(cardId) : null;
      if (kind === 'card' && !card) throw new TypeError('no card ' + cardId);
      const context = kind === 'card' ? { card: copy(card), update: patch => later('card.update', cardId, copy(patch)) } : { card: card ? copy(card) : null };
      const tree = await f(context);
      const kept = new Map(), bitmaps = [];
      const value = describe(tree, kept, bitmaps, 0);
      ons.set(key, kept);
      say('view', { n: data.n, ok: true, value }, bitmaps);
    } catch (error) {
      fault(kind + ' ' + String(data.name), error);
      say('view', { n: data.n, ok: false, error: String((error && error.message) || error).slice(0, 300) });
    }
  } else if (data.t === 'act') {
    const f = (ons.get(String(data.key)) || new Map()).get(data.on);
    if (typeof f === 'function') guarded('view ' + data.key, f, copy(data.value));
  } else if (data.t === 'run') {
    const run = ran.get(String(data.key));
    if (data.at && typeof data.at === 'object') { canvasAt.x = Number(data.at.x) || 0; canvasAt.y = Number(data.at.y) || 0; }
    if (run) guarded('menu ' + data.key, run);
  }
};

fv = Object.freeze({
  api: API,
  plugin: Object.freeze({ ...hello.facts }),
  t: (en, zh) => (/^zh\b/.test(lang) && zh ? (becomes.size ? [...String(zh)].map(ch => becomes.get(ch) ?? ch).join('') : zh) : en),
  settings: Object.freeze({
    add: defs => {
      const list = (Array.isArray(defs) ? defs : [defs]).filter(def => def && typeof def.key === 'string');
      for (const def of list) if (!(def.key in defaults)) defaults[def.key] = copy(def.default);
      later('settings.add', copy(list));
    },
    get: key => copy(key in values ? values[key] : defaults[key]),
    set: (key, value) => { values[key] = copy(value); later('settings.set', key, copy(value)); },
    onChange: (key, f) => {
      if (!watchers.has(key)) { watchers.set(key, new Set()); later('settings.watch', key); }
      watchers.get(key).add(f);
      return () => watchers.get(key).delete(f);
    },
  }),
  commands: Object.freeze({
    add: list => later('commands.add', (Array.isArray(list) ? list : []).map(c => ({
      id: c && c.id, label: label(c && c.label), keywords: Array.isArray(c && c.keywords) ? c.keywords.map(String) : undefined,
      run: callback('command ' + (c && c.id), () => c.run()) }))),
  }),
  menus: Object.freeze({
    card: f => { if (typeof f !== 'function') throw new TypeError('menus.card: a function'); if (menuRows.card.push(f) === 1) later('menus.card'); },
    canvas: f => { if (typeof f !== 'function') throw new TypeError('menus.canvas: a function'); if (menuRows.canvas.push(f) === 1) later('menus.canvas'); },
  }),
  cards: Object.freeze({
    badge: f => { if (typeof f !== 'function') throw new TypeError('cards.badge: a function'); if (badges.push(f) === 1) later('cards.badge'); },
    type: kind => {
      if (!kind || typeof kind.name !== 'string') throw new TypeError('cards.type: {name, label, view}');
      views.card[kind.name] = viewOf(kind, 'cards.type');
      later('cards.type', { name: kind.name, label: label(kind.label), hint: kind.hint === undefined ? undefined : label(kind.hint), settings: copy(kind.settings) });
      return hello.facts.id + '.' + kind.name;
    },
  }),
  panels: Object.freeze({
    add: panel => {
      if (!panel || typeof panel.id !== 'string') throw new TypeError('panels.add: {id, title, view}');
      views.panel[panel.id] = viewOf(panel, 'panels.add');
      later('panels.add', { id: panel.id, title: label(panel.title) });
      return 'plugin.' + hello.facts.id + '.' + panel.id;
    },
  }),
  drop: Object.freeze({ rule: () => { throw new TypeError('drop.rule: not offered to a plugin in a frame'); } }),
  events: Object.freeze({ on: (type, f) => { later('events.on', String(type), callback('events ' + type, f)); } }),
  engine: Object.freeze({
    fetch: async (path, init = {}) => {
      let body = init.body;
      if (body instanceof Blob) body = await body.arrayBuffer();
      else if (ArrayBuffer.isView(body)) body = body.buffer.slice(body.byteOffset, body.byteOffset + body.byteLength);
      else if (body != null && typeof body !== 'string' && !(body instanceof ArrayBuffer)) throw new TypeError('engine.fetch: a body of text or bytes');
      const answer = await call('engine.fetch', String(path), { method: init.method, headers: [...new Headers(init.headers)], body });
      return new Response(answer.status === 204 || answer.status === 304 ? null : answer.body, { status: answer.status, statusText: answer.statusText, headers: answer.headers });
    },
  }),
  canvas: Object.freeze({
    cards: () => [...cards.values()].map(copy),
    card: id => copy(cards.get(id) ?? null),
    update: (id, change) => {
      const card = cards.get(id);
      if (!card || !change || typeof change !== 'object') return false;
      const next = { ...card };
      if (typeof change.title === 'string') next.title = change.title.slice(0, 200);
      if (typeof change.text === 'string') next.text = change.text;
      if (change.settings && typeof change.settings === 'object') next.settings = { ...(card.settings || {}), ...copy(change.settings) };
      cards.set(id, next);
      later('canvas.update', id, copy({ title: change.title, text: change.text, settings: change.settings }));
      return true;
    },
    add: card => {
      const id = 'c' + Date.now().toString(36) + (++made).toString(36) + Math.random().toString(36).slice(2, 8);
      later('canvas.add', { id, type: card && card.type, x: card && card.x, y: card && card.y, settings: copy(card && card.settings) });
      // Here at once, as on the page (an update right after goes to it); FreeVideo's copy replaces it when it comes.
      cards.set(id, { id, type: String(card && card.type), title: '', text: '', settings: copy((card && card.settings) || {}),
        x: Number(card && card.x) || 0, y: Number(card && card.y) || 0, w: 0, h: 0 });
      return id;
    },
    onChange: f => { changes.add(f); return () => changes.delete(f); },
  }),
  redraw: cardId => say('redraw', { card: typeof cardId === 'string' ? cardId : null }),
  ui: Object.freeze(makeUi()),
});

addEventListener('error', event => fault('page', event.error || event.message));
addEventListener('unhandledrejection', event => fault('page', event.reason));


// The plugin's files, as classic scripts (FreeVideo.registerExtension). A file that cannot load this way (an ES module, the
// old way, or one that did not load at all) is handed back to the frame before anything was asked of FreeVideo.
const registered = [];
self.FreeVideo = Object.freeze({ api: API, registerExtension: extension => { registered.push(extension); } });
const files = (Array.isArray(hello.files) && hello.files.length ? hello.files : [hello.entry]).map(String);
// While they load, importScripts takes only these files; after, nothing (one the plugin kept a hold of included).
const listed = new Set(files);
for (const file of files) allowed.add(file);
self.importScripts = (...asked) => {
  for (const one of asked) if (!listed.has(String(one))) throw new TypeError('importScripts: only the plugin\'s own listed files');
  return loadFiles(...asked.map(String));
};
try {
  loadFiles(...files);
} catch (error) {
  listed.clear(); allowed.clear();
  // Nothing falls back to a document: a file written as a module, or one that throws, stops the plugin here.
  const said = String((error && error.message) || error).slice(0, 400);
  say('stop', { reason: 'setup_failed', detail: registered.length ? said
    : said + ' (the page part is loaded as classic scripts: FreeVideo.registerExtension({ api: 1, setup(fv) { ... } }), no export or import)' });
  return;
}
listed.clear(); allowed.clear();
drop('importScripts');
const extension = registered.map(c => (typeof c === 'function' ? { api: API, setup: c }
  : c && typeof c === 'object' && typeof c.setup === 'function' ? { api: c.api ?? API, setup: c.setup.bind(c) } : null)).find(Boolean);
if (!extension) say('stop', { reason: 'not_a_plugin' });
else if (extension.api !== API) say('stop', { reason: 'api_version', detail: 'asks for interface ' + String(extension.api) });
else {
  try {
    const setup = Promise.resolve(extension.setup(fv));
    say('ready');
    setup.catch(error => say('stop', { reason: 'setup_failed', detail: String((error && error.message) || error).slice(0, 500) }));
  } catch (error) {
    say('stop', { reason: 'setup_failed', detail: String((error && error.message) || error).slice(0, 500) });
  }
}
}
"""

FRAME_JS = (r"""// The frame's own way to start the plugin's worker, kept before anything else runs: nothing else here may make a
// Worker or SharedWorker (a worker would be a realm this file never saw).
const MakeWorker = globalThis.Worker;
delete globalThis.Worker;
delete globalThis.SharedWorker;
// FreeVideo: one plugin's page side, in a frame of its own (another origin). `fv` here has the names it has on the page;
// what it does is asked of FreeVideo over the port FreeVideo gave this frame, which does a fixed list of things.
// A peer connection is not governed by the frame's policy (connect-src): its STUN asks go out as UDP to any address a
// plugin names (measured: they reach it), so the frame has none. Taken before any of the plugin's code runs; a fresh one
// would need another realm, and the frame may make no frame or worker.
for (const name of Object.getOwnPropertyNames(globalThis)) if (/^(webkit|moz)?RTC/.test(name)) delete globalThis[name];
// A link the browser acts on ahead (preconnect, dns-prefetch) looks a name up and connects, which no policy governs
// (measured: a frame's preconnect reached a name server and a port). So the frame has no <link> and no <meta>: none in its
// document, none made by name, none in HTML a plugin writes (Trusted Types, the policy's `default` made here first; where a
// browser has none, the same check on each way HTML goes in), and no way to make one otherwise (their classes, XSLT).
// One made elsewhere (a document of its own: createDocument's name, an XML entity's text) is refused where it would come
// in: no node with one in it is adopted, imported or put anywhere. Nor a frame, object or embed: a realm of its own,
// whose createElement this file never saw.
const SHUT = ['link', 'meta', 'iframe', 'frame', 'object', 'embed', 'portal', 'fencedframe'];
const HINTS = new RegExp('<\\s*\\/?\\s*(?:[a-z][\\w.-]*:)?(?:' + SHUT.join('|') + ')(?=[\\s/>]|$)|<!ENTITY|<!DOCTYPE[^>]*\\[', 'i');
const noHints = (what, html) => {
  const text = String(html);
  if (HINTS.test(text)) throw new TypeError(what + ': <link>, <meta>, frames and XML entities are not offered in a frame');
  return text;
};
for (const el of document.querySelectorAll(SHUT.join(', '))) el.remove();   // the document's own (charset, referrer): read already
const lock = (target, name, value) => Object.defineProperty(target, name, { value, writable: false, configurable: false, enumerable: false });
for (const name of ['XSLTProcessor', 'HTMLLinkElement', 'HTMLMetaElement', 'HTMLIFrameElement', 'HTMLFrameElement', 'HTMLObjectElement',
                    'HTMLEmbedElement', 'HTMLPortalElement', 'HTMLFencedFrameElement']) delete globalThis[name];
const makeEl = Document.prototype.createElement, makeElNS = Document.prototype.createElementNS;
const named = name => String(name).toLowerCase().replace(/^.*:/, '');
lock(Document.prototype, 'createElement', function (name, options) {
  if (SHUT.includes(named(name))) throw new TypeError('createElement: <' + named(name) + '> is not offered in a frame');
  return makeEl.call(this, name, options);
});
lock(Document.prototype, 'createElementNS', function (space, name, options) {
  if (SHUT.includes(named(name))) throw new TypeError('createElementNS: <' + named(name) + '> is not offered in a frame');
  return makeElNS.call(this, space, name, options);
});
// Where a node comes in. Read with the browser's own getters, not the node's (a plugin may give a node its own).
const getter = (proto, name) => Object.getOwnPropertyDescriptor(proto, name).get;
const typeOf = getter(Node.prototype, 'nodeType'), nameOf = getter(Element.prototype, 'localName');
const findIn = { 1: Element.prototype.querySelector, 9: Document.prototype.querySelector, 11: DocumentFragment.prototype.querySelector };
const SHUT_ANY = SHUT.join(', ');
const admit = (what, node) => {
  if (node === null || (typeof node !== 'object' && typeof node !== 'function')) return node;   // text
  // A node, by the browser's own getter (a plugin may give a node another prototype); not one: the browser refuses it.
  let type;
  try { type = typeOf.call(node); } catch (error) { return node; }
  if ((type === 1 && SHUT.includes(String(nameOf.call(node)).toLowerCase())) || (findIn[type] && findIn[type].call(node, SHUT_ANY) !== null))
    throw new TypeError(what + ': <link>, <meta> and frames are not offered in a frame');
  return node;
};
const guard = (proto, name, which) => {
  const f = proto && Object.prototype.hasOwnProperty.call(proto, name) && proto[name];
  if (typeof f === 'function') lock(proto, name, function (...args) { (which === 'all' ? args : args.slice(0, 1)).forEach(n => admit(name, n)); return f.apply(this, args); });
};
for (const name of ['appendChild', 'insertBefore', 'replaceChild']) guard(Node.prototype, name);
for (const proto of [Element.prototype, Document.prototype, DocumentFragment.prototype]) {
  for (const name of ['append', 'prepend', 'replaceChildren']) guard(proto, name, 'all');
  guard(proto, 'moveBefore');
}
for (const proto of [Element.prototype, CharacterData.prototype, DocumentType.prototype]) for (const name of ['before', 'after', 'replaceWith']) guard(proto, name, 'all');
{ const f = Element.prototype.insertAdjacentElement; lock(Element.prototype, 'insertAdjacentElement', function (where, node) { return f.call(this, where, admit('insertAdjacentElement', node)); }); }
for (const name of ['insertNode', 'surroundContents']) guard(Range.prototype, name);
for (const name of ['adoptNode', 'importNode']) guard(Document.prototype, name);
{ const f = DOMImplementation.prototype.createDocument;
  lock(DOMImplementation.prototype, 'createDocument', function (space, name, type) {
    if (name && SHUT.includes(named(name))) throw new TypeError('createDocument: <' + named(name) + '> is not offered in a frame');
    return f.call(this, space, name, type);
  }); }
const define = CustomElementRegistry.prototype.define;
lock(CustomElementRegistry.prototype, 'define', function (name, constructor, options) {
  if (options && SHUT.includes(named(options.extends))) throw new TypeError('customElements.define: not over <' + named(options.extends) + '>');
  return define.call(this, name, constructor, options);
});
const command = Document.prototype.execCommand;
if (command) lock(Document.prototype, 'execCommand', function (name, ui, value) {
  if (/^insertHTML$/i.test(String(name))) noHints('execCommand', value);
  return command.call(this, name, ui, value);
});
for (const proto of [Element.prototype, globalThis.ShadowRoot && ShadowRoot.prototype]) {
  const f = proto && proto.setHTML;
  if (typeof f === 'function') lock(proto, 'setHTML', function (html, options) { return f.call(this, noHints('setHTML', html), options); });
}
const TRUSTED = typeof trustedTypes === 'object' && trustedTypes && typeof trustedTypes.createPolicy === 'function';
if (TRUSTED) {
  // The frame's policy allows only this one name (plugin_frames.frame_policy), so a plugin can make no other.
  trustedTypes.createPolicy('default', { createHTML: html => noHints('HTML', html), createScriptURL: url => String(url) });
} else {
  // No Trusted Types here: each way HTML goes in, checked the same.
  const wrapSetter = (proto, name) => {
    const d = proto && Object.getOwnPropertyDescriptor(proto, name);
    if (d && d.set) Object.defineProperty(proto, name, { ...d, configurable: false, set(value) { d.set.call(this, noHints(name, value)); } });
  };
  const wrapCall = (proto, name, at) => {
    const f = proto && proto[name];
    if (typeof f === 'function') lock(proto, name, function (...args) { if (args.length > at) args[at] = noHints(name, args[at]); return f.apply(this, args); });
  };
  wrapSetter(Element.prototype, 'innerHTML');
  wrapSetter(Element.prototype, 'outerHTML');
  wrapSetter(globalThis.ShadowRoot && ShadowRoot.prototype, 'innerHTML');
  wrapCall(Element.prototype, 'insertAdjacentHTML', 1);
  wrapCall(Element.prototype, 'setHTMLUnsafe', 0);
  wrapCall(globalThis.ShadowRoot && ShadowRoot.prototype, 'setHTMLUnsafe', 0);
  wrapCall(Range.prototype, 'createContextualFragment', 0);
  wrapCall(DOMParser.prototype, 'parseFromString', 0);
  for (const name of ['write', 'writeln']) {
    const f = Document.prototype[name];
    if (typeof f === 'function') lock(Document.prototype, name, function (...parts) { return f.apply(this, parts.map(part => noHints(name, part))); });
  }
  if (typeof Document.parseHTMLUnsafe === 'function') { const f = Document.parseHTMLUnsafe; lock(Document, 'parseHTMLUnsafe', html => f.call(Document, noHints('parseHTMLUnsafe', html))); }
}
const [port, hello] = await new Promise(resolve => {
  addEventListener('message', function first(event) {
    if (event.source !== parent || !event.data || event.data.fv !== 'hello' || !event.ports[0]) return;
    removeEventListener('message', first);
    resolve([event.ports[0], event.data]);
  });
});

const WORKER_JS = """ + json.dumps(WORKER_JS) + r""";
// The plugin's own code runs in a worker (no document), when its files load as classic scripts; the frame only passes the
// messages on, each kept under MOST_MESSAGE, and stops a worker that no longer answers. A plugin's page code never runs in
// this document: its cards and panels are views (data) that FreeVideo draws on its own page.
const MOST_MESSAGE = 1024 * 1024, ANSWER_WITHIN = 5000, ASK_EVERY = 2000;
// What a message costs the page to take, counted before it is passed on: a list by its length (a sparse one claims all
// of it), and nothing but plain objects, lists, text, numbers, byte arrays and pictures (ImageBitmap, handed on as they
// came) — a Map, a Set, a Blob or anything else of a kind is over the limit at once, as are 100,000 values.
const PLAIN = new Set([Object.prototype, Array.prototype, null]);
const sizeOf = (value, bitmaps) => {
  let n = 0, seen = 0;
  const walk = v => {
    if (n > MOST_MESSAGE || ++seen > 100000) { n = MOST_MESSAGE + 1; return; }
    if (typeof v === 'string') n += v.length * 2;
    else if (v instanceof ArrayBuffer) n += v.byteLength;
    else if (ArrayBuffer.isView(v)) n += v.byteLength;
    else if (typeof ImageBitmap !== 'undefined' && v instanceof ImageBitmap) { n += 64; if (!bitmaps.includes(v)) bitmaps.push(v); }
    else if (v && typeof v === 'object') {
      if (!PLAIN.has(Object.getPrototypeOf(v))) { n = MOST_MESSAGE + 1; return; }
      if (Array.isArray(v)) n += v.length * 8;
      for (const key of Object.keys(v)) { n += key.length * 2; walk(v[key]); }
    }
    else n += 8;
  };
  walk(value);
  return n;
};
const inWorker = () => new Promise(resolve => {
  let worker;
  const address = URL.createObjectURL(new Blob([WORKER_JS], { type: 'text/javascript' }));
  try { worker = new MakeWorker(address, { name: 'fv-plugin' }); } catch (error) {
    port.postMessage({ t: 'stop', reason: 'setup_failed', detail: 'no worker for its page part' });
    resolve('stopped');
    return;
  }
  const channel = new MessageChannel(), files = (Array.isArray(hello.files) && hello.files.length ? hello.files : [hello.entry]).map(String);
  let heard = Date.now(), spoke = false, over = 0, done = false;
  const end = (reason, detail) => {
    if (done) return;
    done = true;
    clearInterval(watch);
    worker.terminate();
    port.postMessage({ t: 'stop', reason, detail });
  };
  channel.port1.onmessage = ({ data }) => {
    if (done || !data || typeof data !== 'object') return;
    heard = Date.now();
    if (data.t === 'pong') return;
    const bitmaps = [];
    if (sizeOf(data, bitmaps) > MOST_MESSAGE) {
      if (++over >= 20) end('setup_failed', 'its page part kept sending messages over 1 MB');
      else port.postMessage({ t: 'fault', where: 'message', message: 'a message over 1 MB was not passed on' });
      return;
    }
    if (!spoke) { spoke = true; resolve('worker'); }
    port.postMessage(data, bitmaps);
  };
  port.onmessage = ({ data }) => { if (!done) channel.port1.postMessage(data); };
  const watch = setInterval(() => {
    if (Date.now() - heard > ANSWER_WITHIN) end('setup_failed', 'its page part stopped answering');
    else channel.port1.postMessage({ t: 'ping' });
  }, ASK_EVERY);
  worker.postMessage({ hello: { ...hello, files } }, [channel.port2]);
  URL.revokeObjectURL(address);
});
// The plugin's page code runs in its worker and only there: never in this frame's document.
if (typeof MakeWorker === 'function') await inWorker();
else port.postMessage({ t: 'stop', reason: 'setup_failed', detail: 'no worker for its page part' });
""")
