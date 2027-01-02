// Extract Birb's fishing data tables from the bundled game JS into data/game_data.json.
// Usage: node tools/extract_game_data.js game_assets/assets data/game_data.json
// Literals are evaluated in a sandbox where unknown identifiers resolve to inert stubs.
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const [dir, outFile] = process.argv.slice(2);
const files = fs.readdirSync(dir);
// Pick chunks by content, not name: the data tables sit in game-*.js today, but in editors-*.js or main-*.js in
// October 2026 builds. "main" = the chunk with the English text (const X={ui:{...}}), "game" = the one with the fish table.
const LOCALE = /^(ko|zh|zh-cn|de|es|fr|pt|ru)-[\w-]{8}\.js$/;
const jsFiles = files.filter((f) => f.endsWith(".js") && !LOCALE.test(f))
  .sort((a, b) => ["game-", "main-"].findIndex((p) => b.startsWith(p)) - ["game-", "main-"].findIndex((p) => a.startsWith(p)));
const src = Object.fromEntries(jsFiles.map((f) => [f, fs.readFileSync(path.join(dir, f), "utf8")]));
const pick = (re, prefer) => jsFiles.find((f) => f.startsWith(prefer) && re.test(src[f])) ?? jsFiles.find((f) => re.test(src[f]));
const mainFile = pick(/const [\w$]+=\{ui:\{/, "main-") ?? jsFiles.find((f) => f.startsWith("main-"));
const gameFile = pick(/[,;\s][\w$]+=\[\{id:"fish_silver"/, "game-") ?? jsFiles.find((f) => f.startsWith("game-")) ?? mainFile;
const main = src[mainFile], game = src[gameFile];

// Return the source of the bracketed literal starting at src[start] ('[' or '{').
function literalAt(src, start) {
  const open = src[start], close = open === "[" ? "]" : "}";
  const stack = [];
  let depth = 0;
  for (let i = start; i < src.length; i++) {
    const c = src[i];
    if (c === '"' || c === "'") { // string
      for (i++; src[i] !== c; i++) if (src[i] === "\\") i++;
      continue;
    }
    if (c === "`") { // template literal (no nested-template support needed here)
      for (i++; src[i] !== "`"; i++) {
        if (src[i] === "\\") i++;
        else if (src[i] === "$" && src[i + 1] === "{") { let d = 0; for (i++; ; i++) { if (src[i] === "{") d++; else if (src[i] === "}" && --d === 0) break; } }
      }
      continue;
    }
    if (c === "[" || c === "{" || c === "(") depth++;
    else if (c === "]" || c === "}" || c === ")") { depth--; if (depth === 0) return src.slice(start, i + 1); }
  }
  throw new Error("unbalanced literal at " + start);
}

// Index of the bracket that ends a regex match (minified names change every build, so match on content).
function findRe(src, re) {
  const m = src.match(re);
  if (!m) throw new Error("pattern not found: " + re);
  return m.index + m[0].length - 1;
}
function find(src, marker) {
  const i = src.indexOf(marker);
  if (i < 0) throw new Error("marker not found: " + marker);
  return i + marker.length - 1; // position of the opening bracket
}

// Stub: any property access / call yields another stub that stringifies to its path.
function stub(name) {
  const fn = function () {};
  return new Proxy(fn, {
    get(_, k) {
      if (k === Symbol.toPrimitive) return () => name;
      if (k === "toJSON") return () => "<" + name + ">";
      if (k === "toString") return () => name;
      return stub(name + "." + String(k));
    },
    apply(_, __, args) { return stub(name + "(" + args.map((a) => JSON.stringify(a)).join(",") + ")"); },
  });
}
function evalLiteral(srcText, bound = {}) {
  const UrlStub = function () { return { href: "" }; };
  const ctx = new Proxy({}, { has: () => true, get: (_, k) => typeof k === "symbol" ? undefined
    : (k in bound ? bound[k] : k === "URL" ? UrlStub : (k in globalThis && k !== "cl" ? globalThis[k] : stub(String(k)))) });
  return vm.runInNewContext("with(__c){(" + srcText.replace(/import.meta/g, "__importMeta") + ")}", { __c: ctx, JSON, Math, Number, String, Object, Array });
}
const plain = (v) => JSON.parse(JSON.stringify(v));

// Follow a local name through `import{a as b}from"./chunk"` / `export{x as a}` to its literal definition and evaluate it
// (plain data only). Used where a game list spreads arrays/objects defined in other chunks.
const chunkCache = {};
const chunk = (f) => (chunkCache[f] ??= fs.readFileSync(path.join(dir, f), "utf8"));
function resolveIdent(file, name, depth = 0) {
  if (depth > 6) return undefined;
  const src = chunk(file);
  for (const m of src.matchAll(/import\{([^}]*)\}from"\.\/([^"]+)"/g)) {
    for (const part of m[1].split(",")) {
      const [a, b] = part.split(" as ");
      if ((b || a) !== name) continue;
      const tgt = chunk(m[2]);
      let local = a;
      for (const e of tgt.matchAll(/export\{([^}]*)\}/g)) for (const p of e[1].split(",")) {
        const [x, y] = p.split(" as ");
        if ((y || x) === a) local = x;
      }
      return resolveIdent(m[2], local, depth + 1);
    }
  }
  const esc = name.replace(/\$/g, "\\$");
  const d = src.search(new RegExp("[,;{\\s(]" + esc + "=(?![=>])"));
  if (d < 0) return undefined;
  const p = src.indexOf("=", d + 1) + 1;
  const num = src.slice(p, p + 30).match(/^-?[\d.]+(?:e[+-]?\d+)?(?=[,;)}\]])/);
  if (num) return Number(num[0]);
  if (src[p] !== "[" && src[p] !== "{") return undefined;
  return evalLiteral(literalAt(src, p));
}

// Older builds lay some tables out differently: a table that isn't found is left empty (with a warning) instead of
// stopping the whole extraction, so tools/steam_builds.py can still diff them.
const warnings = [];
function soft(label, fn, fallback) {
  try { return fn(); } catch (e) { warnings.push(label); console.warn(`${label} not found in this build: ${e.message}`); return fallback; }
}
// English localization object (const Pe={ui:{...}})
const en = soft("english text", () => evalLiteral(literalAt(main, findRe(main, /const [\w$]+=\{(?=ui:\{)/))), {});

// The fish list spreads other lists (Mine fish, Floor 10 vigil fish, Nest River fish): bind those names to their data.
const fish = soft("fish", () => {
  const fishSrc = literalAt(game, findRe(game, /[,;][\w$]+=\[(?=\{id:"fish_silver")/));
  const fishBound = {};
  for (const [, nm] of [...fishSrc.matchAll(/\.\.\.([\w$]+)/g), ...fishSrc.matchAll(/expeditionFloor:([A-Za-z_$][\w$]*)/g)]) {
    if (nm in fishBound) continue;
    const v = resolveIdent(gameFile, nm);
    if (v !== undefined) fishBound[nm] = v;
  }
  return plain(evalLiteral(fishSrc, fishBound)).filter((f) => f && f.id);
}, []);
// Names for those spread lists live in parallel locale tables in main (English first):
//  Mine fish  : function(e){const{names:i,effects:t}=TBL[e];return Object.fromEntries(LIST.map((e,a)=>[e.id,{name:i[a],...
//  Floor 10   : LIST.map((t,a)=>{...return[t.id,{name:TBL[e][a],...
//  Nest River : function(e){const{carp:i,sturgeon:t,...}=TBL[e];return{[A.id]:{name:i,...},[B.id]:{name:t,...
const spreadNames = {};
try {
  const R = (n) => resolveIdent(mainFile, n);
  const m1 = main.match(/const\{names:[\w$]+,effects:[\w$]+\}=([\w$]+)\[e\];return Object\.fromEntries\(([\w$]+)\.map/);
  if (m1) { const t = R(m1[1]), l = R(m1[2]); if (t?.en && l) l.forEach((f, i) => { spreadNames[f.id] = t.en.names[i]; }); }
  const m2 = main.match(/Object\.fromEntries\(([\w$]+)\.map\(\(t,a\)=>\{[^]{0,600}?name:([\w$]+)\[e\]\[a\]/);
  if (m2) { const l = R(m2[1]), t = R(m2[2]); if (t?.en && l) l.forEach((f, i) => { spreadNames[f.id] = t.en[i]; }); }
  const m3 = main.match(/const\{carp:([\w$]+),sturgeon:([\w$]+)[^}]*\}=([\w$]+)\[e\];return\{\[([\w$]+)\.id\]:\{name:([\w$]+)[^]{0,200}?\[([\w$]+)\.id\]:\{name:([\w$]+)/);
  if (m3) {
    const t = R(m3[3])?.en, a = R(m3[4]), b = R(m3[6]);
    const pick = (v) => (v === m3[1] ? t?.carp : v === m3[2] ? t?.sturgeon : undefined);
    if (a?.id) spreadNames[a.id] = pick(m3[5]);
    if (b?.id) spreadNames[b.id] = pick(m3[7]);
  }
} catch (e) { console.warn("spread fish names not resolved:", e.message); }
for (const f of fish) if (spreadNames[f.id] && (!f.name || /^</.test(f.name))) f.name = spreadNames[f.id];
for (const f of fish) if (typeof f.description === "string" && f.description.startsWith("<")) f.description = "";
// Bind data tables a literal refers to (X.key / X[...] / ...X) when they resolve to plain data in some chunk.
function boundFor(src) {
  const out = {};
  for (const [, nm] of src.matchAll(/(?:^|[^\w$.])([A-Za-z_$][\w$]*)(?=\.[A-Za-z_]|\[)/g)) {
    if (nm in out || /^(Math|Number|String|Object|Array|JSON|e|t|i|n|a|r|o|s)$/.test(nm)) continue;
    try { const v = resolveIdent(gameFile, nm); if (v !== undefined && typeof v === "object") out[nm] = v; } catch { /* not plain data */ }
  }
  return out;
}
const rods = soft("rods", () => {
  const rodsSrc = literalAt(game, findRe(game, /[,;\s][\w$]+=\[(?=\{id:"rod_simple")/));
  return plain(evalLiteral(rodsSrc, boundFor(rodsSrc)));
}, []);
// Dec 25 build renamed speedBonus -> cooldownMultiplier (same values); keep the old key for the Python models
for (const r of rods) if (r.speedBonus === undefined && r.cooldownMultiplier !== undefined) r.speedBonus = r.cooldownMultiplier;
const items = soft("baits", () => {
  const itemsSrc = literalAt(game, findRe(game, /[,;\s][\w$]+=\[(?=\{id:"bait_coastal_chum")/));
  return plain(evalLiteral(itemsSrc, boundFor(itemsSrc)));
}, []);

// Bridge variant fish get names from parallel arrays in main: Ie=[[bridgeId, baseId],...], Be={en:[names...]}
try {
  const p0 = main.indexOf("[[\"bridge_lance_tetra\"");
  const pairsSrc = literalAt(main, p0);
  const pairs = evalLiteral(pairsSrc);
  const rest = main.slice(p0 + pairsSrc.length);
  const names = evalLiteral(literalAt(rest, findRe(rest, /[\w$]+=\{en:\[/)));
  en.fish ??= {};
  pairs.forEach(([bid], i) => { en.fish[bid] = en.fish[bid] || { name: names[i] }; });
} catch (e) { console.warn("bridge fish names not resolved:", e.message); }
const loc = (group, id) => en[group]?.[id] || {};
for (const f of fish) { const l = loc("fish", f.id); f.name = l.name ?? f.name; f.description = l.description ?? f.description; delete f.icon; delete f.color; }
for (const r of rods) { const l = loc("rods", r.id); r.name = l.name ?? r.name; r.description = l.description ?? r.description; delete r.icon; }
for (const it of items) { const l = loc("baits", it.id); it.name = l.name ?? it.name; it.description = l.description ?? it.description; delete it.icon; }

// Sunflower-tree upgrades ("skills"): every {id:"d_...",name:cl.sunflowerUpgrades...} object literal.
const upgrades = [];
const seenSun = new Set();
for (const m of game.matchAll(/\{id:"(d_[a-z_0-9]+)",(?:permanent:![01],)?name:/g)) {
  if (seenSun.has(m[1])) continue;
  { const peek = literalAt(game, m.index); if (/tree:"/.test(peek) || !/costCurrency:/.test(peek) || peek.length > 3000) continue; }
  try {
    const u = plain(evalLiteral(literalAt(game, m.index)));
    const l = en.sunflowerUpgrades?.[u.id] || {};
    const s2 = (v) => (typeof v === "string" ? v : undefined);
    upgrades.push({ id: u.id, name: l.name ?? s2(u.name) ?? u.id, description: l.description ?? s2(u.description) ?? "", cost: u.cost,
      baseCost: u.baseCost, costMultiplier: u.costMultiplier, costAnchors: u.costAnchors,
      costCurrency: u.costCurrency, maxLevel: u.maxLevel, requires: u.requires, extraParent: u.extraParent,
      evolutionRequired: u.evolutionRequired, mineAreaRequired: u.mineAreaRequired, nestTierRequired: u.nestTierRequired,
      parrotRebirbRequired: u.parrotRebirbRequired, permanent: u.permanent });
    seenSun.add(u.id);
  } catch (e) { console.warn("skip upgrade at", m.index, e.message); }
}
// Archivist's Branch (unlocks the Echo Field): its id/parent/evolution are imported constants, so the
// literal above is skipped. Resolve them from the maps chunk ("d_unlock_archivist_tree",N,[e.goldenX,...]).
try {
  const mf = files.find((f) => f.startsWith("maps-") && f.endsWith(".js"));
  const ms = mf ? fs.readFileSync(path.join(dir, mf), "utf8") : "";
  const am = ms.match(/="(d_unlock_archivist_tree)",[\w$]+=(\d+),[\w$]+=\[[\w$]+\.(\w+)/);
  const lit = game.match(/\{id:[\w$]+,name:[\w$]+\("en"\)\.branch,[^}]*?cost:(\d+),costCurrency:"(\w+)",maxLevel:(\d+)/);
  const wn = main.match(/source:"(Defeat the Archivist[^"]*)",effect:"([^"]*)"[\s\S]{0,300}?branch:"([^"]*)"/);
  if (am && lit && !seenSun.has(am[1])) {
    const parent = (ms.match(new RegExp(am[3] + ':"(d_[a-z_0-9]+)"')) || [])[1];
    upgrades.push({ id: am[1], name: wn ? wn[3] : "Archivist's Branch", description: wn ? wn[2] + " " + wn[1] : "",
      cost: Number(lit[1]), costCurrency: lit[2], maxLevel: Number(lit[3]), requires: parent || null,
      evolutionRequired: Number(am[2]), permanent: true });
    seenSun.add(am[1]);
  } else if (!seenSun.has("d_unlock_archivist_tree")) console.warn("archivist branch not resolved");
} catch (e) { console.warn("archivist branch:", e.message); }
// Fishing-relevant upgrade ids as grouped by the game itself.
const fishingIdsSrc = game.match(/const [\w$]+=(\["d_fast_reeling"[^\]]*\])/);
const fishingUpgradeIds = fishingIdsSrc ? JSON.parse(fishingIdsSrc[1]) : [];

// Aquarium tables: milestones (SR), biomes (AR), rarity points (cR), shiny-chance points (dR), tier thresholds (uR), per-tier bonus (hR).
const aquarium = soft("aquarium", () => {
  const aq0 = game.search(/,[\w$]+=\{common:1,uncommon:2,rare:3,epic:4,legendary:5,mythic:6\}/);
  if (aq0 < 0) throw new Error("rarity points table");
  const aqSrc = game.slice(aq0, game.indexOf("=\"coast\"", aq0)).replace(/,[\w$]+$/, "");
  const aqNames = [...aqSrc.matchAll(/,([\w$]+)=[\[{]/g)].map((m) => m[1]).slice(0, 5);   // cR, dR, uR, hR, AR in order
  const aq = (([a, b, c, d, e]) => ({ cR: a, dR: b, uR: c, hR: d, AR: e }))(
    vm.runInNewContext("(()=>{var " + aqSrc.slice(1) + ";return [" + aqNames.join(",") + "]})()"));
  const milestones = plain(evalLiteral(literalAt(game, findRe(game, /[\w$]+=\[(?=\{id:"third_buff_slot")/))));
  for (const m of milestones) { delete m.title; delete m.description; }
  return { rarityPoints: aq.cR, shinyChancePoints: aq.dR, biomeTierThresholds: aq.uR, biomeBonusPerTier: aq.hR,
    biomes: plain(aq.AR).map(({ accentColor, ...b }) => b), milestones };
}, { milestones: [] });

// Levelled upgrades (popcorn P, prestige/feather PR, seed S, mine M, ...): objects with tree:"X" + costCurrency.
const levelUpgrades = [];
const seenLevel = new Set();
for (const m of game.matchAll(/\{id:"([a-z0-9_]+)",name:/g)) {
  if (seenLevel.has(m[1])) continue;
  let src;
  try { src = literalAt(game, m.index); } catch { continue; }
  if (src.length > 4000 || !/tree:"/.test(src) || !/costCurrency:/.test(src)) continue;
  try {
    const u = evalLiteral(src);
    const fnSrc = (f) => (typeof f === "function" && !String(f).startsWith("function () {}") ? String(f) : null);
    const l = en.upgrades?.[u.id] || {};
    const str = (v) => (typeof v === "string" ? v : undefined);
    levelUpgrades.push({ id: u.id, tree: u.tree, name: str(l.name) ?? str(u.name) ?? u.id, description: str(l.description) ?? str(u.description) ?? "",
      baseCost: u.baseCost, cost: typeof u.cost === "number" ? u.cost : undefined, costMultiplier: u.costMultiplier,
      initialLevel: u.initialLevel, costAnchors: Array.isArray(u.costAnchors) ? plain(u.costAnchors) : undefined,
      maxLevel: u.maxLevel, costCurrency: str(u.costCurrency), permanent: u.permanent,
      effectSrc: fnSrc(u.effect), effectDescSrc: fnSrc(u.effectDesc) });
    seenLevel.add(u.id);
  } catch (e) { /* object uses constructs we can't evaluate; skip */ }
}
// Echo shop levels (Dec 25): built with .map() from tables, so not object literals. Content-anchored:
//   [[X.value,"P",10,1.35],...].map(...) with ids from maps {value:"p_echo_value",...} and caps {p_echo_value:999,...};
//   [{id:X.duration,baseCost:100,costMultiplier:2},...] (echoSeeds, caps {[duration]:6,...} in main);
//   {id:X,...,icon:"SUN",tree:"S",initialLevel:0,baseCost:40,...,costCurrency:"echoSeeds"} = s_echo_sunflower.
try {
  const mf = files.find((f) => f.startsWith("maps-") && f.endsWith(".js"));
  const ms = mf ? fs.readFileSync(path.join(dir, mf), "utf8") : "";
  const all = game + main + ms;
  const enName = (id, key) => {
    const m = main.match(new RegExp(`${key}:\\{name:"([^"]+)",description:"([^"]+)"`));
    return m ? [m[1], m[2]] : [id, ""];
  };
  const add = (u) => { if (!seenLevel.has(u.id)) { levelUpgrades.push(u); seenLevel.add(u.id); } };
  const ids = ms.match(/\{value:"(p_echo_value)",capacity:"(p_echo_capacity)",multiplier:"(pr_echo_popcorn_mult)",chance:"(pr_echo_popcorn_chance)"\}/);
  const caps = Object.fromEntries([...(ms.match(/\{p_echo_value:\d+[^}]*\}/) || [""])[0].matchAll(/(\w+):(\d+)/g)].map((m) => [m[1], Number(m[2])]));
  const tbl = game.match(/\[\[[\w$]+\.value,"P",([\d.e]+),([\d.e]+)\],\[[\w$]+\.capacity,"P",([\d.e]+),([\d.e]+)\],\[[\w$]+\.multiplier,"PR",([\d.e]+),([\d.e]+)\],\[[\w$]+\.chance,"PR",([\d.e]+),([\d.e]+)\]\]/);
  if (ids && tbl) {
    [["value", 1, "P"], ["capacity", 2, "P"], ["multiplier", 3, "PR"], ["chance", 4, "PR"]].forEach(([k, i, tree], j) => {
      const id = ids[i];
      const [name, description] = enName(id, id);
      add({ id, tree, name, description, baseCost: Number(tbl[1 + 2 * j]), costMultiplier: Number(tbl[2 + 2 * j]), initialLevel: 1,
            maxLevel: caps[id], costCurrency: tree === "PR" ? "goldenFeathers" : "echoPopcorn", permanent: tree === "PR",
            unlockedBy: "d_archivist_popcorn_echo" });
    });
  } else console.warn("echo P/PR shop not resolved");
  const od = game.match(/\[\{id:[\w$]+\.duration,baseCost:([\d.e]+),costMultiplier:([\d.e]+)\},\{id:[\w$]+\.capacity,baseCost:([\d.e]+),costMultiplier:([\d.e]+)\}\]/);
  const odIds = main.match(/\{duration:"(s_echo_duration)",capacity:"(s_echo_capacity)"\},[\w$]+=\{\[[\w$]+\.duration\]:(\d+),\[[\w$]+\.capacity\]:(\d+)\}/);
  if (od && odIds) {
    add({ id: odIds[1], tree: "S", name: "Clone Duration", description: "Clone duration +2s per level", baseCost: Number(od[1]),
          costMultiplier: Number(od[2]), initialLevel: 0, maxLevel: Number(odIds[3]), costCurrency: "echoSeeds", unlockedBy: "d_archivist_echo_birb" });
    add({ id: odIds[2], tree: "S", name: "Clone Capacity", description: "+1 clone per level", baseCost: Number(od[3]),
          costMultiplier: Number(od[4]), initialLevel: 0, maxLevel: Number(odIds[4]), costCurrency: "echoSeeds", unlockedBy: "d_archivist_echo_birb" });
  } else console.warn("echo clone shop not resolved");
  const sun = game.match(/icon:"SUN",tree:"S",initialLevel:0,baseCost:([\d.e]+),costMultiplier:([\d.e]+),maxLevel:[\w$]+,costCurrency:"echoSeeds"/);
  const sunId = main.match(/="(s_echo_sunflower)",[\w$]+=\d+,[\w$]+=\d+,[\w$]+=(\[[\d,]+\])/);
  const gen = (ms.match(/[,;{ ]l="(d_archivist_echo_seed_generator)"/) || [])[1] || "d_archivist_echo_seed_generator";
  if (sun && sunId) {
    add({ id: sunId[1], tree: "S", name: "Echo Sunflowers", description: "1 Echo Seed per sunflower every 5 s", baseCost: Number(sun[1]),
          costMultiplier: Number(sun[2]), initialLevel: 0, maxLevel: JSON.parse(sunId[2]).length, costCurrency: "echoSeeds", unlockedBy: gen });
  } else console.warn("echo sunflower shop not resolved");
} catch (e) { console.warn("echo shop:", e.message); }

// Expedition common sacrifice milestones (JB): cumulative SP thresholds -> multipliers.
let sacrificeMilestones = [];
try {
  sacrificeMilestones = plain(evalLiteral(literalAt(game, findRe(game, /[\w$]+=\[(?=\{label:"I",cost:100,)/))));
  let cum = 0;
  for (const s of sacrificeMilestones) { cum += s.cost; s.threshold = cum; }
} catch (e) { console.warn("sacrifice milestones not extracted:", e.message); }

// Sunflower tree structure: which upgrades have a station (buyable spot), auto-owned set, spirit chain, parent overrides.
const treeRules = {};
try {
  // Older builds: this.sunflowerUpgradeStations=[{id:...},...]; Dec 25 build: initSunflowerUpgradeStations(){...=function(e){
  // ...v=[nt("d_x",..),{id:"d_y",..}]...}(this.worldWidth);this.sunflowerUpgradeStations=[...e,...AD(),...Pp()]
  let i0 = game.indexOf("initSunflowerUpgradeStations(){");
  if (i0 < 0) i0 = game.indexOf("this.sunflowerUpgradeStations=[");
  const a0 = game.indexOf("this.sunflowerUpgradeStations=[", i0);
  const seg = game.slice(i0, game.indexOf("]", a0) + 1);
  const ids = new Set([...seg.matchAll(/"(d_[a-z0-9_]+)"/g)].map((m) => m[1]));
  for (const [, fn] of seg.matchAll(/\.\.\.([A-Za-z_$][\w$]*)\(/g)) {
    const at = game.indexOf("function " + fn + "(");
    if (at < 0) continue;
    const body = game.slice(at, game.indexOf("}", game.indexOf("map(", at)) + 1);
    for (const m of body.matchAll(/id:"(d_[a-z0-9_]+)"/g)) ids.add(m[1]);
  }
  treeRules.stationIds = [...ids];
  const ao = game.match(/new Set\((\["d_sparrow_legacy"[^\]]*\])\)/);
  treeRules.autoOwnedWithSparrow = ao ? JSON.parse(ao[1]) : [];
  const sc = game.match(/=(\["d_spirit_scouting"[^\]]*\])/);
  treeRules.spiritChain = sc ? JSON.parse(sc[1]) : [];
  treeRules.parentOverrides = plain(evalLiteral(literalAt(game, game.indexOf("={d_gravity_field:") + 1)));
  const ra = game.match(/requiresAllSunflowerParents\(e\)\{[^}]*\}/) || game.match(/function [\w$]+\(e\)\{return"d_desert_auto_potion"===e[^}]*\}/);
  treeRules.requiresAllParents = ra ? [...ra[0].matchAll(/"(d_[a-z0-9_]+)"===e/g)].map((m) => m[1]) : [];
  treeRules.requiresAllEchoKeys = ra ? [...ra[0].matchAll(/===[\w$]+\.(\w+)/g)].map((m) => m[1]) : [];
} catch (e) { console.warn("tree rules not extracted:", e.message); }

// Spirit chain upgrades price themselves as 250 * g^(5*index) with multiplier g (game fn Wg / const _g).
{
  const gm = game.match(/function [\w$]+\(e\)\{const t=[\w$]+\.indexOf\(e\);return 250\*Math\.pow\(([\w$]+),5\*t\)\}/);
  const gv = gm ? Number((game.match(new RegExp("[,;]" + gm[1] + "=([\\d.]+)")) || [])[1]) : NaN;
  for (const u of upgrades) {
    const idx = (treeRules.spiritChain || []).indexOf(u.id);
    if (idx >= 0 && typeof u.baseCost !== "number") {
      u.baseCost = Number.isFinite(gv) ? 250 * Math.pow(gv, 5 * idx) : null;
      u.costMultiplier = Number.isFinite(gv) ? gv : null;
    }
    for (const k of ["cost", "baseCost", "costMultiplier"]) if (typeof u[k] === "string") u[k] = null;  // unresolved expressions
  }
}

// Mine upgrades in the Desert tree's Sandstorm branch (game df list, ids from main's La map, names from qa.en).
try {
  const mapsF = files.find((f) => f.startsWith("maps-") && f.endsWith(".js"));
  const la = (main + (mapsF ? fs.readFileSync(path.join(dir, mapsF), "utf8") : "")).match(/\{temperedGlass:"d_desert_tempered_glass"[^}]*\}/);
  const key2id = la ? Object.fromEntries([...la[0].matchAll(/(\w+):"(d_[a-z0-9_]+)"/g)].map((m) => [m[1], m[2]])) : {};
  const d0 = game.search(/[\w$]+=\[\{id:[\w$]+\.temperedGlass/);
  const dsrc = game.slice(d0, game.indexOf("].map(", d0));
  const order = ["temperedGlass", "goldenReserve", "mineralTracker", "goldenEmblem", "duneConductors", "goldenSand"];
  const qa = main.match(/upgrades:(\[\["Tempered Glass".*?\]\])/);
  const names = qa ? JSON.parse(qa[1]) : [];
  const have = new Set(upgrades.map((u) => u.id));
  for (const m of dsrc.matchAll(/\{id:[\w$]+\.(\w+),requires:(?:[\w$]+\.(\w+)|"(d_[a-z0-9_]+)"),cost:([\d.e]+),costCurrency:"(\w+)",mineAreaRequired:(\d+)\}/g)) {
    const id = key2id[m[1]];
    if (!id || have.has(id)) continue;
    const nm = names[order.indexOf(m[1])] || [m[1], ""];
    upgrades.push({ id, name: nm[0].toUpperCase(), description: nm[1], cost: Number(m[4]), costCurrency: m[5],
                    requires: m[2] ? key2id[m[2]] : m[3], maxLevel: 1, evolutionRequired: 5, mineAreaRequired: Number(m[6]) });
    if (!treeRules.stationIds.includes(id)) treeRules.stationIds.push(id);
  }
} catch (e) { console.warn("mine upgrades not extracted:", e.message); }

// Mine (Crow Cave) tree: main's Ei list (+ deep-mine li list), names from the English _t table.
// Nodes without a cost use Qi(area, branch) = ceil(qi[area-1 (x36 beyond)] * (6 + branch)); the Python side ports that.
let mineTree = [];
try {
  const mm = main.match(/const ([\w$]+)=8,([\w$]+)=\[\{id:"d_mine_deep_mine"/);
  const m0 = mm.index;
  const em = main.slice(m0).match(/,([\w$]+)=\[\{id:[\w$]+,parent:null,area:1,/);
  const eStart = m0 + em.index + em[0].indexOf("[");
  const src = main.slice(m0 + 6, eStart + literalAt(main, eStart).length);
  const r = vm.runInNewContext("(()=>{var " + src + ";return {li:" + mm[2] + ",Ei:" + em[1] + "}})()", { Math, Number, Map });
  // English comes first in each locale table (ft.en, gt.en, _t), so keep the first name seen per id.
  const names = {};
  for (const m of [...main.matchAll(/(d_mine_[a-z_]+):\["((?:[^"\\]|\\.)*)","((?:[^"\\]|\\.)*)"\]/g)]) names[m[1]] ??= [m[2], m[3]];
  mineTree = plain(r.Ei).map((e) => ({ ...e, name: (names[e.id] || [e.id])[0], description: (names[e.id] || [, ""])[1] }));
  // Parrot Forge > Metalwork (Crow Metal Drain) is feature-flagged; this build has isCrowForgeMetalworkAvailable(){return!1}
  {
    const mw = game.match(/isCrowForgeMetalworkAvailable\(\)\{return([^}]*)\}/);
    let v = mw ? mw[1].trim() : "!0";
    if (/^[A-Za-z_$][\w$]*$/.test(v)) {
      const name = v;
      v = "!0";
      for (const m of game.matchAll(/(?:const |[,;])([\w$]+)=(![01])/g)) if (m[1] === name) { v = m[2]; break; }
    }
    treeRules.metalworkAvailable = v !== "!1";
  }
  const qi = main.match(/[\w$]+=(\[240,14400,[^\]]*\])/);
  treeRules.mineQi = qi ? vm.runInNewContext(qi[1]) : null;
} catch (e) { console.warn("mine tree not extracted:", e.message); }


// Echo Field tree (Dec 25 build): game list `const X=[{id:et.E0,...},bD(et.key,cost,parent?,currency?),...]` with ids from
// small key->id maps in the maps chunk, names from main's `{en:{key:["Name","Description"]}}` tables.
let echoTree = [];
try {
  const mapsFile = files.find((f) => f.startsWith("maps-") && f.endsWith(".js"));
  const maps = mapsFile ? fs.readFileSync(path.join(dir, mapsFile), "utf8") : "";
  const key2id = {};
  for (const m of maps.matchAll(/([A-Za-z0-9_$]+):"(d_archivist_[a-z0-9_]+)"/g)) key2id[m[1]] ??= m[2];
  const gtm = maps.match(/=\{E0:([\w$]+),seedGenerator:([\w$]+),/);
  const constVal = (v) => {
    for (const m of maps.matchAll(/[,;\s]([\w$]+)="(d_[a-z0-9_]+)"/g)) if (m[1] === v) return m[2];
    return undefined;
  };
  if (gtm) { key2id.E0 = constVal(gtm[1]); key2id.seedGenerator = constVal(gtm[2]); }
  const names = {};
  // key:["Name","Description"] (either string may be a template literal); English tables come first
  const pairRe = /([A-Za-z0-9_]+):\[(?:"((?:[^"\\]|\\.)*)"|`((?:[^`\\]|\\.)*)`),(?:"((?:[^"\\]|\\.)*)"|`((?:[^`\\]|\\.)*)`)\]/g;
  for (const m of main.matchAll(pairRe)) {
    const k = m[1];
    if (!(k in key2id) || names[k]) continue;
    const clean = (t) => (t ?? "").replace(/\\n/g, " ").replace(/\$\{[^}]*\}/g, "?");
    names[k] = [clean(m[2] ?? m[3]), clean(m[4] ?? m[5])];
  }
  // The rest come from a builder in main: function Bn(e){const[i,a]=Sn[e],...;return{[b.chance]:{name:i,description:a},
  // [b.doubleValue]:{name:c,...},[t]:{name:l,...},...}} with tables Sn={en:["Name","Desc"],...}
  {
    const bm = main.match(/function [\w$]+\(e\)\{((?:const|,)\[[\w$,]+\]=[\w$]+\[e\])+;return\{\[[\w$]+\.chance\]:\{name:[^]*?\.\.\.[\w$]+\(e\)\}\}/);
    if (bm) {
      const varTable = {}, varIdx = {};
      for (const m of bm[0].matchAll(/\[([\w$,]+)\]=([\w$]+)\[e\]/g)) m[1].split(",").forEach((v, i) => { varTable[v] = m[2]; varIdx[v] = i; });
      const enOf = (tbl) => {
        const at = main.search(new RegExp("[,;\\s]" + tbl.replace(/\$/g, "\\$") + "=\\{en:\\["));
        if (at < 0) return null;
        const lit = literalAt(main, main.indexOf("[", at));
        return [...lit.matchAll(/"((?:[^"\\]|\\.)*)"|`((?:[^`\\]|\\.)*)`/g)]
          .map((x) => (x[1] ?? x[2]).replace(/\\n/g, " ").replace(/\$\{[^}]*\}/g, "?"));
      };
      const seedVar = (bm[0].match(/\[([\w$]+)\]:\{name:/) || [])[1];   // the bare [t] entry is the seed generator
      for (const m of bm[0].matchAll(/\[(?:[\w$]+\.(\w+)|([\w$]+))\]:\{name:([\w$]+)(?:,description:([\w$]+))?/g)) {
        const key = m[1] || (m[2] === seedVar ? "seedGenerator" : null);
        if (!key || names[key]) continue;
        const nv = m[3], dv = m[4];
        const tn = enOf(varTable[nv]), td = dv ? enOf(varTable[dv]) : null;
        if (tn) names[key] = [tn[varIdx[nv]] || key, td ? td[varIdx[dv]] || "" : ""];
      }
    }
  }
  if (!names.ascension) {   // Auric Rebirb / Golden Ascension share one table: [rebirbName, rebirbDesc, ascName, ascDesc]
    const xa = main.search(/=\{en:\["Auric Rebirb",/);
    if (xa >= 0) {
      const arr = evalLiteral(literalAt(main, main.indexOf("[", xa)));
      names.ascension = [arr[2], arr[3]];
    }
  }
  if (names.doubleValue && !names.doubleValue[1]) names.doubleValue[1] = "2x Echo Popcorn";   // game: `2x ${echo popcorn name}`
  const l0 = game.search(/=\[\{id:[\w$]+\.E0,name:/);
  const lsrc = literalAt(game, l0 + 1);
  const rootReq = (lsrc.match(/requires:([\w$]+)\}/) || [])[1];
  const e0 = key2id.E0;
  echoTree.push({ id: e0, key: "E0", name: (names.E0 || ["ECHO FIELD"])[0], description: (names.E0 || [, ""])[1], cost: 0,
                  costCurrency: "popcorn", maxLevel: 1, permanent: true, requires: "d_unlock_archivist_tree" });
  for (const m of lsrc.matchAll(/[\w$]+\([\w$]+\.(\w+),([\d.e]+)(?:,(?:[\w$]+\.(\w+)|"(d_[a-z0-9_]+)"))?(?:,"(\w+)")?\)/g)) {
    const [, k, cost, pk, pid, cur] = m;
    echoTree.push({ id: key2id[k], key: k, name: (names[k] || [k])[0], description: (names[k] || [, ""])[1], cost: Number(cost),
                    costCurrency: cur || "echoPopcorn", maxLevel: 1, permanent: true, requires: pk ? key2id[pk] : (pid || e0) });
  }
  // extra gates (game maps Jt/Wt): an upgrade also needs another one owned
  const jt = maps.match(/new Map\(\[\[[\w$]+\.goldenEcho,[^\)]*\]\)/);
  const extra = {};
  if (jt) for (const m of jt[0].matchAll(/\[[\w$]+\.(\w+),(?:[\w$]+\.(\w+)|"(d_[a-z0-9_]+)")\]/g)) extra[key2id[m[1]]] = m[2] ? key2id[m[2]] : m[3];
  treeRules.extraRequires = extra;
  if (seenSun.has("d_unlock_archivist_tree") && !treeRules.stationIds.includes("d_unlock_archivist_tree")) treeRules.stationIds.push("d_unlock_archivist_tree");
  // parent overrides that name echo nodes through the key map (e.g. Rn.boomerang: [Rn.ricochet, Rn.dejaVu])
  const echoRef = (x) => { const m = String(x).match(/^<?[\w$]+\.(\w+)>?$/); return m && key2id[m[1]] ? key2id[m[1]] : x; };
  treeRules.parentOverrides = Object.fromEntries(Object.entries(treeRules.parentOverrides || {}).map(([k, v]) => [echoRef(k), v.map(echoRef)]));
  for (const k of treeRules.requiresAllEchoKeys || []) if (key2id[k]) treeRules.requiresAllParents.push(key2id[k]);
  const have = new Set(upgrades.map((u) => u.id));
  for (const u of echoTree) if (u.id && !have.has(u.id)) { upgrades.push({ ...u, evolutionRequired: undefined }); have.add(u.id); }
  for (const u of echoTree) if (u.id && !treeRules.stationIds.includes(u.id)) treeRules.stationIds.push(u.id);
  if (echoTree.some((u) => !u.id)) console.warn("echo ids unresolved:", echoTree.filter((u) => !u.id).map((u) => u.key));
} catch (e) { console.warn("echo tree not extracted:", e.message); }

// Portal (save key "corruption", Dec 25 build). Content-anchored:
//   maps node table  {...,stability:{cost:15,requires:[]},...}  (one object holds Portal I and Portal II nodes)
//   maps visibility (game Be = maps Ki): base three, link, resonance/reflection/containment, the deep-tree list
//   =["feather_echo",...] (needs deepTreeUnlocked) and the Portal II list =["twin_grain",...] (needs Portal II)
//   maps permanent feather shop {harvest:{cost,growth,max},fissures:...,anchor:...}
//   names: game $2 switch (stability/auto/explosive tables), English {key:["Name","Desc"]} tables otherwise.
// Every node and shop level is paid in Corrupted Feathers (game KT: feathers >= cost, all requires owned).
let portal = null;
try {
  const mapsFile = files.find((f) => f.startsWith("maps-") && f.endsWith(".js"));
  const maps = mapsFile ? fs.readFileSync(path.join(dir, mapsFile), "utf8") : "";
  const nodes = {};
  for (const m of maps.matchAll(/([a-z_]+):\{cost:([\d.e]+),requires:\[([^\]]*)\]\}/g))
    nodes[m[1]] ??= { cost: Number(m[2]), requires: [...m[3].matchAll(/"(\w+)"/g)].map((x) => x[1]) };
  const listOf = (first) => {
    const m = maps.match(new RegExp(`=\\[("${first}"(?:,"\\w+")*)\\]`));
    return m ? [...m[1].matchAll(/"(\w+)"/g)].map((x) => x[1]) : [];
  };
  const deep = listOf("feather_echo"), second = listOf("twin_grain");
  const visible = ["stability", "auto", "explosive", "link", "resonance", "reflection", "containment", ...deep, ...second];
  const langAt = (src, at) => {   // last language key before a position
    const seg = src.slice(Math.max(0, at - 4000), at);
    const ms = [...seg.matchAll(/(?:[{,])(en|pt|es|fr|de|ru|it|pl|tr|ja|ko|zh|"zh-CN"|"pt-BR"):\{/g)];
    return ms.length ? ms[ms.length - 1][1] : null;
  };
  const strRe = String.raw`(?:"((?:[^"\\]|\\.)*)"|\x60((?:[^\x60\\]|\\.)*)\x60)`;
  const clean = (t) => (t ?? "").replace(/\\n/g, " ").replace(/\$\{[^}]*\}/g, "?").replace(/\{(\w+)\}/g, "?");
  const nameOf = (key) => {
    let fallback = null;
    for (const m of game.matchAll(new RegExp(`[{,]${key}:\\[${strRe},${strRe}`, "g"))) {
      const pair = [clean(m[1] ?? m[2]), clean(m[3] ?? m[4])];
      const lang = langAt(game, m.index);
      if (lang === "en") return pair;
      if (!fallback && /^[\x20-\x7e]+$/.test(pair[0] + pair[1])) fallback = pair;   // English table without an en: key
    }
    return fallback;
  };
  const sw = game.match(/function [\w$]+\(e,t,i\)\{switch\(e\)\{case"explosive":[^]*?default:/);
  const tableName = (v) => {
    const at = game.search(new RegExp(`[,;\\s]${v.replace(/\$/g, "\\$")}=\\{`));
    if (at < 0) return null;
    const m = game.slice(at, at + 3000).match(new RegExp(`en:\\[${strRe},${strRe}`));
    return m ? [clean(m[1] ?? m[2]), clean(m[3] ?? m[4])] : null;
  };
  const special = {};
  if (sw) {
    for (const m of sw[0].matchAll(/case"(\w+)":return ([\w$]+)\[[\w$]+\(\)\]\?\?\2\.en/g)) special[m[1]] = tableName(m[2]);
    const ex = sw[0].match(/case"explosive":return\(\([^)]*\)=>\{const\[[\w$,]+\]=([\w$]+)\[/);
    if (ex) special.explosive = tableName(ex[1]);
  }
  const shop = [];
  const sm = maps.match(/\{harvest:\{cost:([\d.e]+),growth:([\d.e]+),max:(\d+)\},fissures:\{cost:([\d.e]+),growth:([\d.e]+),max:(\d+)\},anchor:\{cost:([\d.e]+),growth:([\d.e]+),max:(\d+)\}\}/);
  if (sm) ["harvest", "fissures", "anchor"].forEach((k, i) => {
    const nm = nameOf(k) || [k, ""];
    shop.push({ id: k, name: nm[0], description: nm[1], cost: Number(sm[1 + 3 * i]), growth: Number(sm[2 + 3 * i]), maxLevel: Number(sm[3 + 3 * i]) });
  });
  const list = visible.filter((k) => nodes[k]).map((k) => {
    const nm = special[k] || nameOf(k) || [k, ""];
    return { id: k, name: nm[0], description: nm[1], cost: nodes[k].cost, requires: nodes[k].requires,
             portal: second.includes(k) ? 2 : 1, deepTree: deep.includes(k) };
  });
  portal = { currency: "corruptedFeathers", nodes: list, shop };
  const unnamed = list.filter((n) => n.name === n.id).map((n) => n.id);
  if (unnamed.length) console.warn("portal names unresolved:", unnamed);
  if (!list.length || !shop.length) console.warn("portal tree incomplete:", list.length, "nodes,", shop.length, "shop");
} catch (e) { console.warn("portal not extracted:", e.message); }

const out = {
  _meta: { source: "birb.exe embedded game bundle", extractedAt: new Date().toISOString(), files: [...new Set([gameFile, mainFile])],
    ...(warnings.length ? { missing: warnings } : {}) },
  fish, rods, items, upgrades, fishingUpgradeIds, aquarium, levelUpgrades, sacrificeMilestones, treeRules, mineTree, echoTree, portal,
};
fs.mkdirSync(path.dirname(outFile), { recursive: true });
fs.writeFileSync(outFile, JSON.stringify(out, null, 1));
console.log(`fish ${fish.length}, rods ${rods.length}, items ${items.length}, upgrades ${upgrades.length} (fishing ${fishingUpgradeIds.length}), aquarium milestones ${aquarium.milestones.length}, level upgrades ${levelUpgrades.length}, sacrifice milestones ${sacrificeMilestones.length} -> ${outFile}`);
