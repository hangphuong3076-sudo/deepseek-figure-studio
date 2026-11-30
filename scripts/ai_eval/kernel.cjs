'use strict';
// 把 mcp/lib 内核与 presets 加载到 globalThis（与 mcp/bridge.js、浏览器 <script> 同序）。
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const ROOT = path.join(__dirname, '..', '..');
// --lib <dir> 可指定另一份内核（例如 git show HEAD 导出的旧版），用于改前/改后对照。
const libArg = process.argv.indexOf('--lib');
const LIB = libArg > 0 ? path.resolve(process.argv[libArg + 1]) : path.join(ROOT, 'mcp', 'lib');
const PRESETS = path.join(ROOT, 'presets');
const FILES = ['figdoc.js', 'diagram.js', 'ops.js', 'science.js', 'palette.js', 'presets.js', 'data.js',
  'lineage.js', 'render.js', 'tiff.js', 'export.js', 'ai.js', 'storage.js'];

let loaded = false;
function load() {
  if (loaded) return globalThis;
  for (const f of FILES) vm.runInThisContext(fs.readFileSync(path.join(LIB, f), 'utf8'), { filename: f });
  const read = (f) => JSON.parse(fs.readFileSync(path.join(PRESETS, f), 'utf8'));
  globalThis.FigPresets.load({
    journals: read('journals.json'), templates: read('templates.json'), palettes: read('palettes.json'),
    styles: read('styles.json'), diagramThemes: read('diagram_themes.json'),
  });
  loaded = true;
  return globalThis;
}

module.exports = { load, ROOT, LIB };
