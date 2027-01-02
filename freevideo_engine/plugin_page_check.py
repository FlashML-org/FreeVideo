"""Loads a plugin's page module under a stand-in `fv` and says what it registered (internal; plugins are private for now).

The page module is run by node (when there is one on this computer) against a recording stand-in for the interface a
plugin is given, with no document, window or location (the page part runs in a worker of its own): setup(fv) is called,
then the view of every card kind and panel it registered is called once and what it gives is looked over as FreeVideo
would before drawing it; every input of a card's view is given a value once, and whether that called the card's update
is said (typing). Nothing is drawn and nothing leaves the process. Returns
{ran: bool, registered: {group: count}, errors: [str], hints: [str], actions: [{name, changes: [str], error?}], cards: [...], typing: [...]}
Setup is followed by pressing every command and every row of the card and canvas menus once, on a sample card, and what
each did (cards changed or added, engine calls) is reported; `ran` is False when there is no node."""
import json
import os
import shutil
import subprocess
from pathlib import Path

from . import plugin_environment

HARNESS = r'''
import { pathToFileURL } from 'node:url';
import { readFileSync } from 'node:fs';
import { Script } from 'node:vm';
const entry = process.argv[1], before = process.argv.slice(2);   // web.files: loaded first, in order
globalThis.self ??= globalThis;   // the worker a plugin's page part runs in has `self`, node has not
const errors = [], registered = {};
// What went wrong and the line of the plugin's own file it came from.
const told = (error) => {
  const line = (one) => /\/(web\/[^\s:()]+\.js):(\d+)/.exec(String(one && one.stack || ''));
  let at = line(error);
  // A file that cannot be read as code: an import does not say where, reading it as a script does.
  if (!at && error instanceof SyntaxError) for (const file of [...before, entry]) try { new Script(readFileSync(file, 'utf8'), { filename: file }); } catch (one) { at ??= line(one); }
  return String(error && error.message || error).slice(0, 120) + (at ? ' (' + at[1] + ':' + at[2] + ')' : '');
};
const note = (group) => { registered[group] = (registered[group] || 0) + 1; };
// No document, window or location: the page part runs in a worker of its own, so a plugin that reaches for them fails
// here as it would there. fv.ui makes the same nodes as there (plugin_frame_js makeUi); FreeVideo draws them.
const NODES = new Set(['row', 'column', 'heading', 'text', 'divider', 'list', 'number', 'slider', 'toggle', 'choice', 'field', 'pick', 'image', 'audio', 'video', 'progress', 'button']);
const INPUTS = new Set(['number', 'slider', 'toggle', 'choice', 'field', 'pick']);
const said = (value) => (value && typeof value === 'object' && !Array.isArray(value) ? value.en : value);
const words = (fields) => {
  const out = Object.assign({}, fields);
  for (const key of ['label', 'alt', 'unit', 'aria', 'disabled']) if (key in out && typeof out[key] !== 'boolean' && out[key] != null) out[key] = said(out[key]);
  if (out.confirm && typeof out.confirm === 'object') out.confirm = { title: said(out.confirm.title), body: said(out.confirm.body) };
  if (Array.isArray(out.options)) out.options = out.options.map((o) => (o && typeof o === 'object' && !('en' in o) ? Object.assign({}, o, { label: said(o.label ?? o.value) }) : said(o)));
  return out;
};
// Every name goes to the page as text or as {en, zh, ...}; one with no English is shown as nothing at all.
const nameless = (value) => !(typeof value === 'string' ? value : value && typeof value === 'object' && typeof value.en === 'string' && value.en);
const named = (value, what) => { if (nameless(value)) errors.push(what + ': no label (words, or {en: ..., zh: ...})'); };
const node = (kind) => (fields = {}) => Object.assign(words(fields), { node: kind });
const box = (kind) => (children = [], fields = {}) => Object.assign({}, fields, { node: kind, children });
const ui = { row: box('row'), column: box('column'), heading: (value) => ({ node: 'heading', value: said(value) }),
  text: (value, fields = {}) => Object.assign({}, fields, { node: 'text', value: said(value) }), divider: () => ({ node: 'divider' }),
  list: (items = []) => ({ node: 'list', items }), number: node('number'), slider: node('slider'), toggle: node('toggle'), choice: node('choice'),
  field: node('field'), pick: node('pick'), image: node('image'), audio: node('audio'), video: node('video'), progress: node('progress'), button: node('button') };
// What a view gives, looked over as FreeVideo would before drawing it (view/clean: the shape) plus what the check only
// only points out (one fill in a view, a danger key with its question's title): its problems, its hints, and its inputs
// and keys to try.
// About how tall a view is drawn in a card (288 px wide inside it, view.css): a card is at most 900 and fades out
// below (core/cardBox FIT), so a view clearly taller is pointed out. Not a measure: the page measures the real one.
const TALL = { heading: 24, text: 18, divider: 17, number: 56, slider: 56, toggle: 32, choice: 56, field: 56, pick: 56, image: 162,
  video: 162, audio: 48, progress: 24, button: 32 };
const tallness = (n, depth = 0) => {
  if (!n || typeof n !== 'object' || depth > 8) return 0;
  const kids = (list) => (Array.isArray(list) ? list.slice(0, 500) : []).map((c) => tallness(c, depth + 1));
  if (n.node === 'column') { const k = kids(n.children); return k.reduce((a, b) => a + b, 0) + 8 * Math.max(0, k.length - 1); }
  if (n.node === 'row') return Math.max(0, ...kids(n.children));
  if (n.node === 'list') return 20 * (Array.isArray(n.items) ? n.items.length : 0);
  if (n.node === 'text') return 18 * Math.max(1, Math.ceil(String(n.value ?? '').length / 45));
  return TALL[n.node] || 0;
};
// The fields of a node that make FreeVideo refuse the whole view (view/clean): the first one that is wrong.
const GAPS = ['s', 'm', 'l'], ALIGNS = ['start', 'center', 'end', 'between'], given = (value) => value !== undefined && value !== null;
const field = (n) => {
  const number = (key) => given(n[key]) && !(typeof n[key] === 'number' && Number.isFinite(n[key])) && n.node + ' ' + key + ': not a number';
  const oneOf = (key, list) => given(n[key]) && !list.includes(n[key]) && n.node + ' ' + key + ': one of ' + list.join(', ');
  const text = (key) => given(n[key]) && typeof n[key] !== 'string' && n.node + ' ' + key + ': not text (use String(...))';
  switch (n.node) {
    case 'row': case 'column': return (!Array.isArray(n.children) && n.node + ': its nodes go in a list, [a, b]') || oneOf('gap', GAPS) || oneOf('align', ALIGNS);
    case 'list': return !Array.isArray(n.items) && 'list: its nodes go in a list, [a, b]';
    case 'heading': return (typeof n.value !== 'string' || !n.value) && 'heading: no words';
    case 'text': return text('value') || oneOf('tone', ['normal', 'warn', 'error']) || oneOf('lines', [1, 2, 3]);
    case 'number': case 'slider':
      return (n.node === 'slider' && !(given(n.min) && given(n.max)) && 'slider: needs min and max') || number('min') || number('max') || number('step') || number('value')
        || (n.min > n.max && n.node + ': min over max') || (given(n.step) && n.step <= 0 && n.node + ' step: over 0') || text('unit');
    case 'field': return text('value');
    case 'choice': {
      if (!Array.isArray(n.options) || !n.options.length || n.options.length > 1000) return 'choice options: a list of 1 to 1000';
      const values = n.options.map((o) => (o && typeof o === 'object' ? o.value : o));
      if (!values.every((v) => typeof v === 'string' && v)) return 'choice options: each a text, or {value: text, label}';
      return given(n.value) && !values.includes(n.value) && 'choice value: ' + JSON.stringify(n.value).slice(0, 40) + ' is not one of its options';
    }
    case 'pick': return (given(n.value) && !(typeof n.value === 'object' && typeof n.value.id === 'string' && n.value.id) && 'pick value: the {id} its on was given, or null')
      || oneOf('accept', ['image', 'video', 'audio', 'any']);
    case 'progress': return number('value') || text('label');
    case 'button': return oneOf('kind', ['plain', 'fill', 'quiet', 'danger']) || (n.disabled !== true && n.disabled !== false && text('disabled')) || text('aria');
    default: return false;
  }
};
const lookOver = (tree, name) => {
  const problems = [], hints = [], inputs = [], keys = [];
  let count = 0, fills = 0;
  const walk = (n, depth) => {
    if (depth > 8) { problems.push('deeper than 8'); return; }
    if (++count > 500) { problems.push('more than 500 nodes'); return; }
    if (!n || typeof n !== 'object' || Array.isArray(n)) { problems.push('a node that is not an fv.ui node'); return; }
    if (!NODES.has(n.node)) { problems.push('no node ' + (typeof n.node === 'string' ? n.node.slice(0, 20) : typeof n.node) + ' (use fv.ui)'); return; }
    const wrong = field(n);
    if (wrong) problems.push(wrong);
    if ((INPUTS.has(n.node) || ['button', 'audio', 'video'].includes(n.node)) && !(typeof n.label === 'string' && n.label)) problems.push('a ' + n.node + ' with no label');
    if (n.node === 'image' && !(typeof n.alt === 'string' && n.alt)) problems.push('an image with no alt');
    if (['image', 'audio', 'video'].includes(n.node) && !n.bitmap && (typeof n.src !== 'string'
        || (!/^(job|work|input):[^\s\\\0]{1,600}$/.test(n.src) && /^[a-z][a-z0-9+.-]*:|^\/\//i.test(n.src))))
      problems.push('a ' + n.node + ' src that is not a path of the plugin\'s own routes or a media id');
    if (n.node === 'button' && n.kind === 'fill' && ++fills === 2) hints.push('more than one fill key in a view (only the first is drawn as fill)');
    if (n.node === 'button' && n.kind === 'danger' && !(n.confirm && n.confirm.title)) hints.push('a danger key with no confirm title');
    if (n.node === 'button' && n.disabled === true) hints.push('a key greyed with no reason (disabled: words saying why it cannot be pressed)');
    if (n.node === 'choice' && Array.isArray(n.options)) {
      const values = n.options.map((o) => (o && typeof o === 'object' ? o.value : o));
      const twice = values.find((v, k) => values.indexOf(v) !== k);
      if (twice !== undefined) problems.push('a choice with the option value ' + JSON.stringify(twice).slice(0, 40) + ' twice');
    }
    if (INPUTS.has(n.node) && typeof n.on === 'function') inputs.push(n);
    if (n.node === 'button' && typeof n.on === 'function' && !n.disabled) keys.push(n);
    for (const child of [...(Array.isArray(n.children) ? n.children : []), ...(Array.isArray(n.items) ? n.items : [])]) walk(child, depth + 1);
  };
  walk(tree, 1);
  const tall = 42 + 28 + tallness(tree);      // the head drawn above it and the card's padding
  if (name.startsWith('card ') && tall > 900) hints.push('about ' + tall + ' px tall: a card shows 900 at most and fades out below (put the rest in a panel)');
  const named = (list) => [...new Set(list)].map((p) => name + ' view: ' + p);
  return { problems: named(problems), hints: named(hints), inputs, keys };
};
const typedValue = (n) => (n.node === 'toggle' ? !n.value : n.node === 'choice' ? (() => { const o = (n.options || []).map((x) => (x && typeof x === 'object' ? x.value : x)); return o[1] ?? o[0]; })()
  : n.node === 'field' ? 'typed text' : n.node === 'pick' ? { id: 'w1', name: 'A work' } : typeof n.max === 'number' ? n.max : 1);
const updates = [], views = [], commands = [], cardMenus = [], canvasMenus = [], fetches = [], hints = [];
const defaults = {};
let serial = 0, corner = 0;
const board = [{ id: 'c1', type: 'text', title: 'Sample', text: 'sample text', settings: {}, x: 0, y: 0 }];
const copy = (value) => JSON.parse(JSON.stringify(value));
const fn = (group, after) => (...args) => { note(group); if (after) after(...args); };
const list = (value) => Array.isArray(value) ? value : value && typeof value === 'object' ? [value] : [];
// As the page takes a setting (plugins/settings): anything else throws there, and with it the plugin's whole setup.
const setting = (row) => {
  const key = row && row.key, no = (why) => { throw new TypeError('settings.add: ' + why); };
  if (typeof key !== 'string' || !/^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/.test(key)) no('a key of letters, digits, - or _');
  if (!['toggle', 'choice', 'number', 'text'].includes(row.type)) no(key + ': type is toggle, choice, number or text');
  if (row.type === 'choice' && !(Array.isArray(row.options) && row.options.length && row.options.length <= 100 && row.options.every((o) => o && typeof o === 'object' && typeof o.value === 'string')))
    no(key + ': options is a list of {value, label}');
  if ([row.min, row.max, row.step].some((n) => n !== undefined && !(typeof n === 'number' && Number.isFinite(n))) || (row.step ?? 1) <= 0) no(key + ': min, max and step are numbers');
  named(row.label, 'settings.add: ' + key);
  if (row.default === undefined) hints.push('settings.add: ' + key + ' has no default');
};
// The rows of a menu as the page keeps them: it leaves out one with no id, no run or in no list.
const menuRows = (value, where) => {
  if (value !== undefined && value !== null && !Array.isArray(value)) errors.push(where + ': a list of rows, [{id, label, run}]');
  return (Array.isArray(value) ? value : []).filter((row) => {
    if (!row || typeof row.id !== 'string' || typeof row.run !== 'function') { errors.push(where + ': a row with an id, a label and run()'); return false; }
    named(row.label, where + ' ' + row.id);
    return true;
  });
};
const NAME = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$/;
const ownName = (value, where) => { if (typeof value !== 'string' || !NAME.test(value) || value.startsWith('node-')) throw new TypeError(where + ': a name of letters, digits, -, _ or .'); return 'try.' + value; };
const viewOf = (given, where) => {
  if (given && typeof given.view === 'function') return given.view;
  throw new TypeError(given && typeof given.render === 'function' ? where + ': render(el) is replaced by view({card}), which returns fv.ui nodes that FreeVideo draws' : where + ': a view({card}) that returns fv.ui nodes');
};
const fv = {
  api: 1, plugin: { id: 'try', name: 'Try', version: '0.0.0' }, t: (en, zh) => en,
  settings: { add: (rows) => { for (const row of list(rows)) { setting(row); note('settings'); if (!(row.key in defaults)) defaults[row.key] = row.default; } },
              get: (key) => defaults[key], set: (key, value) => { defaults[key] = value; }, onChange: fn('settings.onChange') },
  commands: { add: (rows) => { for (const row of menuRows(rows, 'commands.add')) { note('commands'); commands.push(row); } } },
  menus: { canvas: (f) => { note('menus'); canvasMenus.push(f); }, card: (f) => { note('menus'); cardMenus.push(f); } },
  panels: { add: (p) => { note('panels'); const mode = ownName(p && p.id, 'panels.add: id'); named(p.title, 'panels.add ' + p.id + ': title'); views.push(['panel ' + p.id, viewOf(p, 'panels.add'), { card: null }]); return 'plugin.' + mode; } },
  cards: { type: (d) => { note('cards'); const type = ownName(d && d.name, 'cards.type: name'); named(d.label, 'cards.type ' + d.name);
            views.push(['card ' + d.name, viewOf(d, 'cards.type'), { card: { id: 'c1', type, title: '', text: '', settings: copy(d.settings || {}) }, update: (...args) => { updates.push(args); } }]); return type; },
          badge: fn('badge') },
  drop: { rule: () => { throw new TypeError('drop.rule: not offered to plugins'); } }, events: { on: fn('events') },
  engine: { fetch: async (path, init) => { fetches.push(String(path) + (init && init.method ? ' ' + init.method : '')); return { ok: true, status: 200, json: async () => ({}), text: async () => '' }; } },
  canvas: { add: (row) => { note('canvas'); if (row && row.x === 0 && row.y === 0) corner += 1; const card = Object.assign({ id: 'n' + (++serial), title: '', text: '', settings: {}, x: 0, y: 0 }, copy(row || {})); board.push(card); return card.id; },
            card: (id) => { const found = board.find((c) => c.id === id); return found ? copy(found) : null; },
            cards: () => copy(board), onChange: fn('canvas.onChange'),
            update: (id, patch) => { note('canvas'); const found = board.find((c) => c.id === id); if (!found) { hints.push('canvas.update: no card with the id ' + JSON.stringify(id) + ' (canvas.add returns the new card\'s id, a string)'); return false; } const next = copy(patch || {}); if (next.settings) next.settings = { ...found.settings, ...next.settings }; Object.assign(found, next); return true; } },
  redraw: () => undefined,
  ui,
};
const actions = [], typing = [];
const snapshot = () => JSON.stringify(board);
const act = async (name, run) => {
  const before = copy(board), fetchesBefore = fetches.length;
  const row = { name, changes: [] };
  try { await run(); } catch (error) { row.error = told(error); }
  for (const card of board) {
    const old = before.find((c) => c.id === card.id);
    if (!old) row.changes.push('added card ' + card.id + ' (' + card.type + ')');
    else for (const key of ['title', 'text', 'settings', 'type']) if (JSON.stringify(old[key]) !== JSON.stringify(card[key])) row.changes.push(card.id + '.' + key + ': ' + JSON.stringify(old[key]).slice(0, 40) + ' -> ' + JSON.stringify(card[key]).slice(0, 40));
  }
  for (const f of fetches.slice(fetchesBefore)) row.changes.push('engine.fetch ' + f);
  actions.push(row);
};
try {
  // As the page loads it: FreeVideo.registerExtension({api, setup}) while the module is imported, or a default export
  // (an object with setup, or the setup function itself), or a named export setup.
  const given = [];
  globalThis.FreeVideo = Object.freeze({ api: 1, registerExtension: (extension) => { given.push(extension); } });
  for (const file of before) await import(pathToFileURL(file).href);
  const module = await import(pathToFileURL(entry).href);
  let plugin = given.length ? given[given.length - 1] : null;
  const fallback = module.default;
  if (!plugin && fallback && typeof fallback.setup === 'function') plugin = fallback;
  if (!plugin && typeof fallback === 'function') plugin = { api: 1, setup: fallback };
  if (!plugin && typeof module.setup === 'function') plugin = { api: module.api ?? 1, setup: module.setup };
  if (!plugin || typeof plugin.setup !== 'function') throw new Error('not a plugin: use FreeVideo.registerExtension({ api: 1, setup(fv) { ... } })');
  if (plugin.api !== 1) throw new Error('asks for interface ' + String(plugin.api) + ' (it is 1)');
  await plugin.setup(fv);
  for (const [name, view, context] of views) {
    updates.length = 0;
    let tree;
    try { tree = await view(context); } catch (error) { errors.push(name + ' view: ' + told(error)); continue; }
    const looked = lookOver(tree, name), inputs = looked.inputs;
    errors.push(...looked.problems);
    hints.push(...looked.hints);
    // Type into every input the view gives: its `on` is called once with a value, and for a card the card's update
    // must be called for what was typed to be kept.
    if (name.startsWith('card ') && inputs.length) {
      const before = updates.length;
      for (const n of inputs) {
        try { await n.on(typedValue(n)); } catch (error) { errors.push(name + ' typing: ' + told(error)); }
      }
      typing.push({ name, controls: inputs.length, update_called: updates.length > before });
    }
  }
  // Run what a person would press: every command once, every row of the card menu on the sample card and of the canvas menu.
  for (const command of commands) if (command && typeof command.run === 'function') await act('command ' + (command.id || command.label), () => command.run());
  for (const menu of cardMenus) {
    let rows = [];
    try { rows = menuRows(await menu(copy(board[0])), 'menus.card'); } catch (error) { errors.push('card menu: ' + told(error)); }
    for (const row of rows) if (row && row.enabled !== false && typeof row.run === 'function') await act('card menu ' + (row.id || row.label), () => row.run());
  }
  for (const menu of canvasMenus) {
    let rows = [];
    // As on the page: the rows are asked for ahead, with no place yet, and it is written into the same object at the press.
    const at = { x: 0, y: 0 };
    try { rows = menuRows(await menu(at), 'menus.canvas'); } catch (error) { errors.push('canvas menu: ' + told(error)); }
    at.x = at.y = 10;
    for (const row of rows) if (row && row.enabled !== false && typeof row.run === 'function') {
      corner = 0;
      await act('canvas menu ' + (row.id || row.label), () => row.run());
      if (corner) hints.push('menus.canvas: the row ' + row.id + ' puts its card at 0, 0: read the place inside run (at => [{id, label, run: () => ... at.x, at.y}])');
    }
  }
  for (const row of actions) if (row.error) errors.push(row.name + ': ' + row.error);
} catch (error) { errors.push(told(error)); }
console.log(JSON.stringify({ registered, errors, hints, actions, cards: board, typing }));
'''


def node():
    return os.environ.get('FV_NODE') or shutil.which('node')


def load(entry, before=()):
    """{ran, registered, errors} for the page module at `entry` (a file inside the plugin's page folder, e.g. web/index.js),
    after the files `before` (web.files, in the same folder) in their order.
    The module is loaded from a copy of its first folder, with a package.json that makes .js files modules, as the page does."""
    program = node()
    if not program:
        return dict(ran=False, registered={}, errors=[], hints=[], actions=[], cards=[], typing=[])
    entry = Path(entry).resolve()
    import tempfile
    try:
        with tempfile.TemporaryDirectory() as directory:
            top = next((parent for parent in [entry, *entry.parents] if parent.parent.name == 'web' or parent.name == 'web'), entry.parent)
            top = top if top.name == 'web' else entry.parent
            copy = Path(directory) / top.name
            shutil.copytree(top, copy, symlinks=False)
            (Path(directory) / 'package.json').write_text('{"type": "module"}', encoding='utf-8')
            first = [str(copy / Path(file).resolve().relative_to(top)) for file in before]
            done = subprocess.run([program, '--input-type=module', '--eval', HARNESS, str(copy / entry.relative_to(top)), *first], capture_output=True,
                                  text=True, timeout=30, env=plugin_environment.for_plugin())
            value = json.loads(done.stdout.strip().splitlines()[-1])
    except (OSError, ValueError, IndexError, subprocess.TimeoutExpired):
        return dict(ran=False, registered={}, errors=[], hints=[], actions=[], cards=[], typing=[])
    return dict(ran=True, registered=value.get('registered') or {}, errors=value.get('errors') or [], hints=value.get('hints') or [],
                actions=value.get('actions') or [], cards=value.get('cards') or [], typing=value.get('typing') or [])
