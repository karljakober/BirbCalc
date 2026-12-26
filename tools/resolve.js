// Usage: node resolve.js NAME [NAME...]
// Prints the definition snippet of a game-file local name, following imports into
// sibling chunks (main, maps, audio, ...). Env N = snippet length (default 500).
const fs = require('fs'), path = require('path');
const dir = path.join(__dirname, '..', 'game_assets', 'assets');
const GAME = require('fs').readdirSync(dir).find((f) => f.startsWith('game-') && f.endsWith('.js'));
const N = +process.env.N || 500;
const cache = {};
const read = f => cache[f] || (cache[f] = fs.readFileSync(path.join(dir, f), 'utf8'));

function imports(file) {
  const src = read(file), out = {};
  for (const m of src.slice(0, 3000000).matchAll(/import\{([^}]*)\}from"\.\/([^"]+)"/g))
    for (const p of m[1].split(',')) {
      const [a, b] = p.split(' as ');
      out[(b || a).trim()] = { file: m[2], name: a.trim() };
    }
  return out;
}
function exportsOf(file) {
  const src = read(file), out = {};
  const em = src.match(/export\{([^}]*)\}\s*;?\s*$/);
  if (em) for (const p of em[1].split(',')) { const [a, b] = p.split(' as '); out[(b || a).trim()] = a.trim(); }
  return out;
}
function find(src, name) {
  const e = name.replace(/[$]/g, '[$]');
  const re = new RegExp('(?:[,;{}\\s(]|^)(?:const |let |var )?(?:function ' + e + '\\(|' + e + '=(?!=))');
  const m = re.exec(src);
  return m ? m.index : -1;
}
function resolve(file, name, depth = 0) {
  const src = read(file);
  const i = find(src, name);
  if (i >= 0 || depth > 4) return { file, name, i };
  const imp = imports(file)[name];
  if (!imp) return { file, name, i };
  const local = exportsOf(imp.file)[imp.name] || imp.name;
  return resolve(imp.file, local, depth + 1);
}
for (const name of process.argv.slice(2)) {
  const r = resolve(GAME, name);
  console.log('== ' + name + ' [' + r.file + ':' + r.name + '] @' + r.i);
  if (r.i >= 0) console.log(read(r.file).slice(r.i, r.i + N));
}
