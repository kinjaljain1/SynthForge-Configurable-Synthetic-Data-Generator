#!/usr/bin/env node
/*
 * Builds POST /api/v1/generation-jobs request bodies with the web app's own code.
 *
 * It loads code/frontend/src/js/*.js the way the served page does (sorted, joined into one
 * script), with small stand-ins for window, document and localStorage, then drives the wizard
 * through the same actions a user clicks: "Use this sample", "Load an example file" +
 * "Convert to canonical schema", "Create empty schema", a testing profile, and the
 * distribution editor. Every body comes from SF.buildSubmission(w), so it is exactly what the
 * browser would send. Nothing in a body is written by hand here.
 *
 * Usage:
 *   node code/test/frontend_payloads.js OUT_DIR [--volume N] [--only a,b] [--seed N]
 *
 *   --volume   the user's "default volume" setting (rows for each root entity), default 1000
 *   --only     write only the named cases (file names without .json)
 *   --seed     seeds Math.random inside the page, so ids such as request_id repeat run to run
 *
 * Writes OUT_DIR/<case>.json for each case and OUT_DIR/index.json listing them.
 */
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const args = process.argv.slice(2);
const opt = (name, dflt) => { const i = args.indexOf(name); return i >= 0 ? args[i + 1] : dflt; };
const outDir = args.find((a, i) => !a.startsWith('--') && !(i > 0 && args[i - 1].startsWith('--')));
if (!outDir) { console.error('usage: frontend_payloads.js OUT_DIR [--volume N] [--only a,b] [--seed N]'); process.exit(2); }
const volume = Number(opt('--volume', 1000));
const only = opt('--only', '') ? new Set(opt('--only').split(',')) : null;
const seed = Number(opt('--seed', 20261206));

const JS_DIR = path.resolve(__dirname, '..', 'frontend', 'src', 'js');
const source = fs.readdirSync(JS_DIR).filter((f) => f.endsWith('.js')).sort()
  .map((f) => fs.readFileSync(path.join(JS_DIR, f), 'utf8')).join('\n');

// ---- a page without a screen ------------------------------------------------------------------
function makePage() {
  const store = new Map();
  const noop = () => {};
  const element = () => ({ innerHTML: '', classList: { add: noop, remove: noop, toggle: noop }, addEventListener: noop, focus: noop, setAttribute: noop, style: {}, dataset: {} });
  const document = {
    querySelector: () => null, querySelectorAll: () => [], getElementById: () => null, addEventListener: noop,
    createElement: element, body: element(), documentElement: element(),
  };
  const sandbox = {
    console, setTimeout, clearTimeout, setInterval, clearInterval, Promise, JSON, URL, Blob: globalThis.Blob, TextEncoder, TextDecoder,
    document,
    localStorage: { getItem: (k) => (store.has(k) ? store.get(k) : null), setItem: (k, v) => store.set(k, String(v)), removeItem: (k) => store.delete(k) },
    location: { hash: '', pathname: '/', search: '' }, history: { replaceState: noop }, navigator: {},
    addEventListener: noop, scrollTo: noop, matchMedia: () => ({ matches: false, addEventListener: noop }),
  };
  sandbox.window = sandbox;
  const ctx = vm.createContext(sandbox);
  // a seeded Math.random so request ids, field ids and rule ids are the same every run
  vm.runInContext(`(() => { let a = ${seed} >>> 0; Math.random = () => { a = (a + 0x6d2b79f5) | 0; let t = Math.imul(a ^ (a >>> 15), 1 | a); t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t; return ((t ^ (t >>> 14)) >>> 0) / 4294967296; }; })();`, ctx);
  vm.runInContext(source, ctx, { filename: 'synthforge-web.js' });
  const SF = ctx.SF;
  // no screen: rendering and toasts do nothing; the wizard's pauses take no time
  SF.render = noop; SF.renderRegion = noop; SF.toast = noop; SF.sleep = () => Promise.resolve();
  SF.loadState();
  SF.state.settings.defaultVolume = volume;
  SF.state.settings.seedStrategy = 'fixed';
  SF.state.wizard = SF.newWizard(SF.state.settings);
  return SF;
}

const el = (dataset = {}, extra = {}) => ({ dataset, ...extra });

// ---- how a user gets a schema into the wizard ------------------------------------------------------
async function fromSample(SF, key, projectName) {
  const w = SF.state.wizard;
  w.project.name = projectName; w.source = 'sample';
  SF.act.setSample(el({ val: key }));
  SF.act.useSample();
  return w;
}

async function fromImport(SF, format, projectName, { paste = false } = {}) {
  const w = SF.state.wizard;
  w.project.name = projectName; w.source = 'import';
  SF.act.setFormat(el({ val: format }));
  SF.act.loadExample(el({ val: format }));
  if (paste) { w.pasteMode = true; w.pasteText = w.files.primary.text; }
  await SF.act.processSchema();
  if (!w.schema) throw new Error(`${format}: import failed: ${w.importError || (w.processing && w.processing.error)}`);
  return w;
}

// A file the user picks (what SF.readUpload stores once the FileReader finishes), then "Convert".
async function fromFile(SF, format, filename, text, projectName) {
  const w = SF.state.wizard;
  w.project.name = projectName; w.source = 'import';
  SF.act.setFormat(el({ val: format }));
  w.files = { primary: { name: filename, size: text.length, progress: 100, text, error: null }, dictionary: null };
  await SF.act.processSchema();
  if (!w.schema) throw new Error(`${filename}: import failed: ${w.importError || (w.processing && w.processing.error)}`);
  return w;
}

// A fictional schema where each member has at most one card: member_cards.member_id is a
// UNIQUE foreign key, so the relationship is one-to-one.
const ONE_TO_ONE_SQL = `CREATE TABLE members (
  member_id   INTEGER PRIMARY KEY,
  full_name   VARCHAR(60) NOT NULL,
  joined_on   DATE NOT NULL
);
CREATE TABLE member_cards (
  card_id     INTEGER PRIMARY KEY,
  member_id   INTEGER NOT NULL UNIQUE REFERENCES members(member_id),
  card_tier   VARCHAR(8) NOT NULL CHECK (card_tier IN ('BASIC','GOLD')),
  issued_on   DATE NOT NULL
);
CREATE TABLE visits (
  visit_id    INTEGER PRIMARY KEY,
  member_id   INTEGER NOT NULL REFERENCES members(member_id),
  visited_at  TIMESTAMP NOT NULL
);
`;

// The same idea with the uniqueness as a table constraint (CONSTRAINT ... UNIQUE (owner_id)),
// the way the organisers' retail_orders.sql declares loyalty_accounts.customer_id.
const ONE_TO_ONE_TABLE_SQL = `CREATE TABLE owners (
  owner_id    INTEGER PRIMARY KEY,
  nickname    VARCHAR(40) NOT NULL
);
CREATE TABLE garden_plots (
  plot_id     VARCHAR(9) NOT NULL,
  owner_id    INTEGER NOT NULL,
  plot_size   INTEGER NOT NULL CHECK (plot_size BETWEEN 4 AND 40),
  CONSTRAINT pk_garden_plots PRIMARY KEY (plot_id),
  CONSTRAINT uq_plot_owner UNIQUE (owner_id),
  CONSTRAINT fk_plot_owner FOREIGN KEY (owner_id) REFERENCES owners (owner_id)
);
`;

async function fromManual(SF, projectName) {
  const w = SF.state.wizard;
  w.project.name = projectName; w.source = 'manual';
  SF.act.createManual();
  return w;
}

// The distribution editor: pick each type the field offers, as the select + inputs do.
// careful: only choices whose values the field can hold (no fixed values on unique or patterned
// fields, no counting sequence on a bounded non-key number), as a careful user would pick them.
function setDistributions(SF, w, careful) {
  const S = SF.state.ui;
  const set = (entity, field, type, params) => {
    S.distSel = entity + '.' + field;
    SF.act.setDistType(el({}, { value: type }));
    for (const [k, v] of Object.entries(params || {})) {
      if (k === 'weights') for (const [cat, pct] of Object.entries(v)) SF.act.setWeight(el({ val: cat }, { value: String(pct) }));
      else SF.act.setDistParam(el(typeof v === 'number' ? { key: k, num: '1' } : { key: k }, { value: String(v) }));
    }
  };
  const done = new Set();
  for (const e of w.schema.entities) {
    for (const f of e.fields) {
      if (SF.fkOf(w.schema, e.name, f.name)) continue;
      const fixed = (o) => o === 'constant' || (o === 'weighted' && f.type !== 'enum' && f.type !== 'boolean');
      const risky = (o) => (fixed(o) && (f.pk || f.unique || f.pattern || f.semantic === 'person.email'))
        || (o === 'sequential' && SF.isNum(f.type) && !f.pk && f.max != null);
      const opts = SF.distOptions(f, false).filter((o) => o !== 'auto' && !(careful && risky(o)));
      const type = opts.find((o) => !done.has(f.type + ':' + o));
      if (!type) continue;
      done.add(f.type + ':' + type);
      const [lo, hi] = SF.isNum(f.type) ? SF.numRange(f) : [0, 0];
      const params = {
        uniform: SF.isNum(f.type) ? { min: lo, max: hi } : {},
        normal: { mean: SF.round((lo + hi) / 2, 2), std: SF.round((hi - lo) / 6, 2) || 1 },
        skewed: SF.isNum(f.type) ? { min: lo, max: hi, skew: 2.4 } : {},
        sequential: SF.isDate(f.type) ? { stepMinutes: 60 } : { start: lo || 1, step: 1 },
        constant: f.type === 'enum' ? { value: f.enum[0] } : f.type === 'boolean' ? { value: 'true' } : SF.isNum(f.type) ? { value: lo } : { value: 'FIXED' },
        weighted: f.type === 'enum' ? {} : f.type === 'boolean' ? { pTrue: 70 } : { categories: 'alpha, beta, gamma' },
        pattern: { pattern: f.genPattern || 'ABC-####' },
      }[type];
      set(e.name, f.name, type, params);
    }
  }
}

// ---- the cases --------------------------------------------------------------------------------
const SAMPLES = ['retail', 'banking', 'shipment', 'customer_api'];
const FORMATS = ['sql', 'json_schema', 'openapi', 'csv_dict', 'canonical'];

function cases(SF0) {
  const profiles = SF0.PROFILES.map((p) => p.key);
  const list = [];
  for (const s of SAMPLES) for (const p of profiles) list.push({ name: `sample_${s}__${p}`, make: (SF) => fromSample(SF, s, `Sample ${s}`), profile: p });
  for (const f of FORMATS) for (const p of profiles) list.push({ name: `import_${f}__${p}`, make: (SF) => fromImport(SF, f, `Import ${f}`), profile: p });
  list.push({ name: 'import_sql__pasted', make: (SF) => fromImport(SF, 'sql', 'Pasted SQL', { paste: true }), profile: 'mixed' });
  list.push({ name: 'manual__mixed', make: (SF) => fromManual(SF, 'Hand-built schema'), profile: 'mixed' });
  for (const s of SAMPLES) list.push({ name: `sample_${s}__distributions`, make: (SF) => fromSample(SF, s, `Sample ${s}`), profile: 'mixed', distributions: true });
  for (const f of FORMATS) list.push({ name: `import_${f}__distributions`, make: (SF) => fromImport(SF, f, `Import ${f}`), profile: 'mixed', distributions: true });
  for (const s of SAMPLES) list.push({ name: `sample_${s}__careful_distributions`, make: (SF) => fromSample(SF, s, `Sample ${s}`), profile: 'mixed', distributions: 'careful' });
  for (const f of FORMATS) list.push({ name: `import_${f}__careful_distributions`, make: (SF) => fromImport(SF, f, `Import ${f}`), profile: 'mixed', distributions: 'careful' });
  list.push({ name: 'import_sql__one_to_one_total_600', make: (SF) => fromFile(SF, 'sql', 'members.sql', ONE_TO_ONE_SQL, 'Members one-to-one'), profile: 'mixed', total: 600 });
  list.push({ name: 'import_sql__one_to_one_table_unique_600', make: (SF) => fromFile(SF, 'sql', 'garden_plots.sql', ONE_TO_ONE_TABLE_SQL, 'Garden plots one-to-one'), profile: 'mixed', total: 600 });
  const organisers = path.resolve(__dirname, '..', '..', 'docs', 'Data and FAQs', 'SynthForge_Sample_Data', '01_schemas', 'relational_etl', 'retail_orders.sql');
  if (fs.existsSync(organisers)) list.push({ name: 'import_sql__organisers_retail_total_600', make: (SF) => fromFile(SF, 'sql', 'retail_orders.sql', fs.readFileSync(organisers, 'utf8'), 'Organisers retail'), profile: 'mixed', total: 600 });
  list.push({ name: 'sample_retail__all_formats', make: (SF) => fromSample(SF, 'retail', 'All formats'), profile: 'mixed', formats: SF0.OUTPUTS.map(([k]) => k) });
  return list;
}

(async () => {
  fs.mkdirSync(outDir, { recursive: true });
  const index = [];
  for (const c of cases(makePage())) {
    if (only && !only.has(c.name)) continue;
    const SF = makePage();
    const w = await c.make(SF);
    SF.initConfigForSchema(w);                                   // what "Next" does after step 1
    SF.applyProfile(w, c.profile);                                // a profile card in step 4
    if (c.distributions) setDistributions(SF, w, c.distributions === 'careful');
    if (c.formats) w.config.formats = c.formats.slice();
    if (c.total) SF.act.setTotalVolume(el({}, { value: String(c.total) }));   // "Total record volume" in step 3
    const check = SF.stepCheck(4);
    const body = SF.buildSubmission(w);
    fs.writeFileSync(path.join(outDir, c.name + '.json'), JSON.stringify(body, null, 2) + '\n');
    index.push({ name: c.name, profile: c.profile, source: body.schema.source, source_format: body.schema.source_format,
      rules: body.profile.rules.length, total_records: body.generation_config.total_records, step4_ok: check.ok, step4_msg: check.msg || null });
  }
  fs.writeFileSync(path.join(outDir, 'index.json'), JSON.stringify(index, null, 2) + '\n');
  console.log(`wrote ${index.length} request bodies to ${outDir}`);
})().catch((e) => { console.error(e && e.stack || e); process.exit(1); });
