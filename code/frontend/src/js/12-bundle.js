/* ==========================================================================
   SynthForge - "Upload ready-made files" mode of the wizard
   --------------------------------------------------------------------------
   For users who already have a generation_config.json (and, when it asks for
   defects or anomalies, a profile.json) plus one or more schema files in any
   supported format. Step 1 collects and checks the files in the browser,
   step 5 reviews them, and Generate sends them all together in one
   multipart request:
     POST {base}/runs              config, schemas (one or more), profile, formats
     GET  {base}/runs/{id}/download  everything written, as one zip
   The checks here give immediate feedback only. The backend repeats them and
   is the authority: whatever it refuses is shown as it says it.
   ========================================================================== */
'use strict';
{
const W = () => SF.state.wizard;
const esc = SF.esc, I = SF.icon;

const MAX_BYTES = 10 * 1048576;
const SCHEMA_EXT = ['.sql', '.ddl', '.txt', '.json', '.yaml', '.yml', '.csv'];
// Mirrors code/src/synthforge/profiles.py (PROFILE_PCT_KEYS, profile_problems) and the defect
// catalogue in code/src/synthforge/mutation/catalog.py. The backend checks again on submit.
const PCT_KEYS = ['bad_pct', 'anomaly_pct', 'boundary_valid_pct'];
const DEFECT_IDS = ['NULL_VALUE', 'BLANK_VALUE', 'MISSING_FIELD', 'INVALID_TYPE', 'MALFORMED_DATE', 'OUT_OF_RANGE',
  'EXCESSIVE_LENGTH', 'ILLEGAL_CHARACTERS', 'INVALID_ENUM', 'DUPLICATE_RECORD', 'DUPLICATE_KEY', 'BROKEN_FOREIGN_KEY',
  'ORPHAN_RECORD', 'INCONSISTENT_FIELD_COMBINATION', 'VALUE_OUTLIER', 'BOUNDARY_VALUE', 'LATE_OR_OUT_OF_ORDER_EVENT',
  'MISSING_BATCH', 'SCHEMA_DRIFT', 'TIMESTAMP_GAP', 'VOLUME_SPIKE', 'DISTRIBUTION_SHIFT'];
// Mirrors CONFIG_KEYS in code/src/synthforge/server/uploads.py (read_config).
const CONFIG_KEYS = ['seed', 'volume', 'defects', 'quality_mix', 'distributions', 'boundary_cases', 'outputs', 'mode',
  'config_id', 'config_version', 'date_range', 'schema', 'pipeline', 'api'];
// The formats sent with the upload: b.formats is a comma-separated list; '' means the config's own outputs.formats.
// Older saved states may hold 'all'.
const bundleFormats = (b) => (b.formats === 'all' ? [...SF.OUTPUT_KEYS] : String(b.formats || '').split(',').filter((k) => SF.OUTPUT_KEYS.includes(k)));
// Pipeline mode writes JSON Lines batches only (the backend refuses other formats there).
const KIND_FORMAT = { 'SQL DDL': 'sql', OpenAPI: 'openapi', 'Canonical JSON': 'canonical', 'JSON Schema': 'json_schema' };
// entity.field -> type, from the uploaded schemas the browser parsers can read (null: none could be read)
const fieldTypes = (b) => {
  const types = {}; let read = false;
  b.schemas.forEach((r) => { const format = KIND_FORMAT[r.kind]; if (!format || r.text == null) return;
    try { SF.importSchema({ format, text: r.text, name: r.name }).schema.entities.forEach((e) => e.fields.forEach((f) => { types[`${e.name}.${f.name}`] = f.type; })); read = true; } catch (e) { /* the backend reports it */ } });
  return read ? types : null;
};
const bundleBlockers = (b) => {
  const c = b.config && b.config.data; if (!c) return [];
  const p = b.profile && b.profile.data;
  const mix = (p && p.quality_mix) || {};
  const defects = Array.isArray(c.defects) && c.defects.length ? c.defects
    : (p && Number(mix.bad_pct) > 0 && Array.isArray(p.suggested_defects) ? p.suggested_defects : []);
  const types = fieldTypes(b);
  return SF.typedOutputBlockers(defects.filter((d) => isObj(d)).map((d) => { const t = isObj(d.target) ? d.target : {};
    const key = t.entity && t.field ? `${t.entity}.${t.field}` : null;
    return { label: `${key || 'any field'} (${d.defect_id})`, defect: d.defect_id, type: types && key ? types[key] || null : null }; }));
};
const allowedFormats = (c, b) => (c && c.mode === 'pipeline' ? ['jsonl'] : b ? SF.allowedOutputs(bundleBlockers(b)) : SF.OUTPUT_KEYS);

SF.bundleState = (w = W()) => {
  if (!w.bundle) w.bundle = { schemas: [], config: null, profile: null, formats: '', result: null, error: null };
  return w.bundle;
};
const extOf = (name) => (String(name).match(/\.[^.]+$/) || [''])[0].toLowerCase();
const parseJSON = (text) => { try { return { ok: true, data: JSON.parse(text) }; } catch (e) { return { ok: false }; } };
const isObj = (x) => x && typeof x === 'object' && !Array.isArray(x);

/* What in a config asks for defects or anomalies (same rule as the backend's anomaly_requests). */
SF.bundleAnomalyRequests = (config) => {
  const found = ['defects', 'boundary_cases'].filter((k) => Array.isArray(config[k]) && config[k].length).map((k) => `${k} (${config[k].length})`);
  const mix = config.quality_mix; if (!isObj(mix)) return found;
  const levels = [['quality_mix.dataset', mix.dataset], ...Object.entries(isObj(mix.entities) ? mix.entities : {}).map(([n, l]) => [`quality_mix.entities.${n}`, l])];
  levels.forEach(([where, level]) => { if (!isObj(level)) return; PCT_KEYS.forEach((k) => { const v = level[k]; if (typeof v === 'number' && v > 0) found.push(`${where}.${k} ${v}`); }); });
  return found;
};
/* Why a document is not a profile (same rules as the backend's profile_problems). */
SF.bundleProfileProblems = (data) => {
  if (!isObj(data)) return ['it is not a JSON object'];
  const out = [];
  const looksConfig = ['volume', 'schema', 'defects', 'outputs'].some((k) => k in data);
  if (typeof data.profile_id !== 'string' || !data.profile_id.trim()) out.push('it has no profile_id' + (looksConfig ? ' (it looks like a generation config: upload that in the config slot)' : ''));
  const mix = data.quality_mix;
  if (!isObj(mix)) out.push('it has no quality_mix object');
  else {
    const given = PCT_KEYS.filter((k) => k in mix);
    if (!given.length) out.push(`quality_mix has none of ${PCT_KEYS.join(', ')}`);
    given.forEach((k) => { const v = mix[k]; if (typeof v !== 'number' || v < 0 || v > 100) out.push(`quality_mix.${k} must be a number from 0 to 100, not ${JSON.stringify(v)}`); });
  }
  const sug = 'suggested_defects' in data ? data.suggested_defects : [];
  if (!Array.isArray(sug)) out.push('suggested_defects must be a list');
  else sug.forEach((d, i) => { const id = isObj(d) ? d.defect_id : null; if (typeof id !== 'string' || !id) out.push(`suggested_defects[${i}] has no defect_id`); else if (!DEFECT_IDS.includes(id)) out.push(`suggested_defects[${i}] names an unknown defect ${id}`); });
  return out;
};
/* A rough label for a schema file; the backend detects the format itself. */
const schemaKind = (rec) => {
  const e = extOf(rec.name); const t = rec.text.slice(0, 4000);
  if (e === '.sql' || e === '.ddl' || /create\s+table/i.test(t)) return 'SQL DDL';
  if (e === '.yaml' || e === '.yml' || /"?openapi"?\s*:/.test(t)) return 'OpenAPI';
  if (e === '.csv') return /field_name|data_type/i.test(t.split('\n')[0] || '') ? 'CSV data dictionary' : 'CSV template';
  if (/"canonical_version"|"entities"\s*:/.test(t)) return 'Canonical JSON';
  if (/"\$schema"|"properties"\s*:/.test(t)) return 'JSON Schema';
  return 'Schema file';
};

/* Re-checks every slot; the results are kept on the records so the page can show them. */
SF.bundleCheckAll = (w = W()) => {
  const b = SF.bundleState(w);
  b.schemas.forEach((r) => { if (r.text != null) r.kind = schemaKind(r); });
  const c = b.config;
  if (c && c.text != null) {
    const p = parseJSON(c.text);
    c.data = p.ok && isObj(p.data) ? p.data : null;
    c.error = !p.ok ? 'This is not valid JSON, so it cannot be a generation config.'
      : !isObj(p.data) ? 'A generation config is a JSON object.'
      : ('profile_id' in p.data && 'quality_mix' in p.data && !('volume' in p.data)) ? 'This looks like a profile, not a generation config: upload it in the profile slot.'
      : (CONFIG_KEYS.filter((k) => k in p.data).length < 2 || 'entities' in p.data) ? 'This does not look like a generation config (seed, volume, schema, defects, ...). A schema goes in the schema slot.'
      : null;
    c.asks = c.data && !c.error ? SF.bundleAnomalyRequests(c.data) : [];
  }
  const p = b.profile;
  if (p && p.text != null) {
    const j = parseJSON(p.text);
    const problems = j.ok ? SF.bundleProfileProblems(j.data) : ['it is not valid JSON'];
    p.data = j.ok && !problems.length ? j.data : null;
    p.error = problems.length ? `${p.name} is not a valid profile: ${problems.join('; ')}.` : null;
  }
  b.missingProfile = !!(c && !c.error && c.asks && c.asks.length && !p);
  return b;
};
SF.bundleCheck = () => {
  const w = W(); const b = SF.bundleCheckAll(w);
  if (!w.project.name.trim()) return { ok: false, msg: 'Give the project a name to continue.' };
  if (!b.config) return { ok: false, msg: 'Upload the generation config (generation_config.json).' };
  if (b.config.error) return { ok: false, msg: 'Generation config: ' + b.config.error };
  if (!b.schemas.length) return { ok: false, msg: 'Upload at least one schema file.' };
  const bad = b.schemas.find((r) => r.error); if (bad) return { ok: false, msg: `${bad.name}: ${bad.error}` };
  if (b.profile && b.profile.error) return { ok: false, msg: b.profile.error };
  if (b.missingProfile) return { ok: false, msg: `This config asks for defects or anomalies (${b.config.asks.join(', ')}), so it needs a profile. Upload a profile JSON.` };
  if ([...b.schemas, b.config, b.profile].some((r) => r && r.text == null && !r.error)) return { ok: false, msg: 'Still reading the files.' };
  return { ok: true };
};

const readInto = (slot, file) => {
  const w = W(); const b = SF.bundleState(w);
  const rec = { name: file.name, size: file.size, text: null, error: null };
  const allowed = slot === 'schemas' ? SCHEMA_EXT : ['.json'];
  if (slot === 'schemas') { b.schemas = b.schemas.filter((r) => r.name !== file.name); b.schemas.push(rec); } else b[slot] = rec;
  b.result = null; b.error = null;
  if (!allowed.includes(extOf(file.name))) rec.error = `"${extOf(file.name) || 'no extension'}" is not accepted here. Expected ${allowed.join(', ')}.`;
  else if (!file.size) rec.error = 'The file is empty.';
  else if (file.size > MAX_BYTES) rec.error = 'The file is larger than 10 MB.';
  if (rec.error) { rec.text = ''; SF.bundleCheckAll(w); SF.touch(); SF.render(); return; }
  const fr = new FileReader();
  fr.onload = () => { rec.text = String(fr.result); SF.bundleCheckAll(w); SF.touch(); SF.render(); };
  fr.onerror = () => { rec.error = 'The file could not be read.'; rec.text = ''; SF.render(); };
  fr.readAsText(file);
};

/* ---------- step 1: the three upload slots ---------- */
const fileLine = (slot, r, i) => `<div class="file-row">${I('file', 20)}<div class="grow" style="min-width:0"><div class="row between"><b class="small">${esc(r.name)}</b><span class="tiny muted">${SF.bytes(r.size)}${r.kind ? ' · ' + esc(r.kind) : ''}</span></div>
  ${r.error ? `<div class="tiny" style="color:#B43226">${esc(r.error)}</div>` : r.text == null ? '<div class="tiny muted">Reading…</div>' : `<div class="tiny muted">${slot === 'config' ? (r.asks && r.asks.length ? 'Asks for defects or anomalies: ' + esc(r.asks.join(', ')) : 'Asks for valid data only') : slot === 'profile' ? 'Profile ' + esc((r.data && r.data.profile_id) || '') + ' · ready' : 'Ready'}</div>`}</div>
  <button class="icon-btn sm" data-act="bundleRemove" data-slot="${slot}" data-i="${i}" aria-label="Remove ${SF.attr(r.name)}">${I('x', 14)}</button></div>`;
const zone = (slot, title, hint, multiple, accept) => `<label class="dropzone" data-bdrop="${slot}" for="bfile-${slot}" tabindex="0" role="button" aria-label="Upload ${SF.attr(title)}"><span class="dz-ic">${I('upload', 20)}</span><b>${title}</b><span class="small muted"><span class="link">Browse files</span> or drag and drop · ${esc(hint)}</span></label>
  <input id="bfile-${slot}" type="file" class="sr-only" ${multiple ? 'multiple' : ''} accept="${accept}" data-change="bundlePick" data-slot="${slot}">`;
SF.bundleStep1HTML = () => {
  const b = SF.bundleCheckAll();
  const tag = (t, cls) => `<span class="chip ${cls}">${t}</span>`;
  const profileNeed = b.config && !b.config.error && b.config.asks ? (b.config.asks.length ? tag('required by this config', 'coral') : tag('not needed by this config', '')) : tag('required when the config asks for defects', '');
  return `<p class="small muted mt">Upload a generation configuration, its schema files and, when the configuration asks for defects or anomalies, a profile. Nothing is sent yet: everything is checked here and sent together at the last step.</p>
    <div class="stack mt">
      <div><div class="row between mb-s"><b class="small">1. Generation config</b>${tag('required', 'coral')}</div>
        ${b.config ? fileLine('config', b.config, 0) : zone('config', 'generation_config.json', '.json', false, '.json')}</div>
      <div><div class="row between mb-s"><b class="small">2. Schema files</b>${tag('one or more', 'coral')}</div>
        ${b.schemas.map((r, i) => fileLine('schemas', r, i)).join('')}
        ${zone('schemas', b.schemas.length ? 'Add another schema file' : 'Schema files', 'SQL DDL, JSON Schema, OpenAPI, CSV template + data dictionary, canonical JSON', true, SCHEMA_EXT.join(','))}</div>
      <div><div class="row between mb-s"><b class="small">3. Error profile</b>${profileNeed}</div>
        ${b.profile ? fileLine('profile', b.profile, 0) : zone('profile', 'profile.json', '.json', false, '.json')}
        ${b.missingProfile ? `<div class="callout err mt-s" data-region="missing-profile">${I('alert', 16)}<div><b>A profile is required.</b> This config asks for defects or anomalies (${esc(b.config.asks.join(', '))}), so upload the error profile it is meant to use${b.config.data.profile_file || b.config.data.profile ? ` (the config names <span class="mono">${esc(String(b.config.data.profile_file || b.config.data.profile).split('/').pop())}</span>)` : ''}.</div></div>` : ''}
        ${b.profile && b.profile.error ? `<div class="callout err mt-s" data-region="profile-error">${I('alert', 16)}<div><b>This profile cannot be used.</b> ${esc(b.profile.error)}</div></div>` : ''}
      </div>
    </div>`;
};

/* ---------- step 5: review, downloads, send ---------- */
const sendFormData = (b) => {
  const fd = new FormData();
  const blob = (r, type) => new Blob([r.text], { type });
  fd.append('config', blob(b.config, 'application/json'), b.config.name);
  b.schemas.forEach((r) => fd.append('schemas', blob(r, 'text/plain'), r.name));
  if (b.profile) fd.append('profile', blob(b.profile, 'application/json'), b.profile.name);
  // Only formats the config's mode can write; none ticked sends '' (the config's own outputs.formats)
  const allowed = allowedFormats(b.config && b.config.data, b);
  fd.append('formats', bundleFormats(b).filter((k) => allowed.includes(k)).join(','));
  return fd;
};
SF.bundleStep5HTML = () => {
  const w = W(); const b = SF.bundleCheckAll(w); const v = SF.bundleCheck();
  const c = b.config && b.config.data; const p = b.profile && b.profile.data;
  const kv = (l, val) => `<div class="kv"><span>${l}</span><b>${val}</b></div>`;
  const vol = c && isObj(c.volume) ? Object.entries(c.volume).map(([k, x]) => `${esc(k)} ${typeof x === 'number' ? SF.fmt(x) : 'per parent'}`).join(' · ') : '-';
  return `<div class="narrow">
    <h2 class="title">Review and generate</h2>
    <p class="subtitle">These files are sent together, in one request, when you click Generate. Nothing has been sent yet.</p>
    ${b.error ? `<div class="callout err mb" data-region="backend-error">${I('alert', 16)}<div><b>The backend refused these files.</b> ${esc(b.error)}</div></div>` : ''}
    ${!v.ok ? `<div class="callout err mb">${I('alert', 16)}<div>${esc(v.msg)} <button class="link" data-act="goStep" data-step="1">Back to the files</button></div></div>` : ''}
    <section class="section"><h3 class="sec mb">Files to send</h3>
      <div class="table-wrap"><table class="tbl"><thead><tr><th>Part</th><th>File</th><th>Detected as</th><th class="num">Size</th></tr></thead><tbody>
      ${b.config ? `<tr><td>config</td><td class="mono">${esc(b.config.name)}</td><td>Generation config</td><td class="num">${SF.bytes(b.config.size)}</td></tr>` : ''}
      ${b.schemas.map((r) => `<tr><td>schemas</td><td class="mono">${esc(r.name)}</td><td>${esc(r.kind || '')}</td><td class="num">${SF.bytes(r.size)}</td></tr>`).join('')}
      ${b.profile ? `<tr><td>profile</td><td class="mono">${esc(b.profile.name)}</td><td>Error profile</td><td class="num">${SF.bytes(b.profile.size)}</td></tr>` : '<tr class="muted"><td>profile</td><td colspan="3">No profile uploaded</td></tr>'}
      </tbody></table></div></section>
    ${c ? `<section class="section"><h3 class="sec mb">Generation config</h3><div class="kv-grid">
      ${kv('Config', esc(c.config_id || b.config.name))}${kv('Seed', esc(String(c.seed ?? '-')))}${kv('Volume', vol)}
      ${kv('Date range', c.date_range ? esc(`${c.date_range.start || '?'} to ${c.date_range.end || '?'}`) : '-')}${kv('Defect rules', Array.isArray(c.defects) ? c.defects.length : 0)}${kv('Asks for', b.config.asks.length ? esc(b.config.asks.join(', ')) : 'valid data only')}
    </div></section>` : ''}
    ${p ? `<section class="section"><h3 class="sec mb">Error profile</h3><div class="kv-grid">
      ${kv('Profile', esc(p.profile_id))}${kv('Quality mix', esc(PCT_KEYS.filter((k) => k in p.quality_mix).map((k) => `${k} ${p.quality_mix[k]}`).join(' · ')))}${kv('Suggested defects', (p.suggested_defects || []).length)}
    </div></section>` : ''}
    <section class="section"><div class="field"><label>Output formats</label>${SF.formatChecks(bundleFormats(b), 'bundleFormat', 'bundleAllFormats', allowedFormats(c, b))}
      <p class="tiny muted mt-s">${c && c.mode === 'api' ? 'API mode writes its own request, response and contract files; these formats are not used.'
        : c && c.mode === 'pipeline' ? 'Pipeline mode writes JSON Lines batches only.' : esc(SF.typedOutputNote(bundleBlockers(b)))}
        ${bundleFormats(b).length ? '' : `None ticked: the formats in the configuration are used${c && c.outputs && Array.isArray(c.outputs.formats) && c.outputs.formats.length ? ` (${esc(c.outputs.formats.join(', '))})` : ''}.`}</p></div></section>
    <section class="section"><div class="actions-2">
      <div><button class="btn primary lg" style="width:100%" data-act="submitBundle" ${v.ok ? '' : 'disabled'}>${I('zap', 18)} Generate Synthetic Dataset</button><p class="tiny muted">Sends the config, ${b.schemas.length} schema file(s)${b.profile ? ' and the profile' : ''} together to <span class="mono">POST ${esc(SF.backend.base())}/runs</span>.</p></div>
      <div><button class="btn lg" style="width:100%" data-act="bundleDlZip" ${b.config ? '' : 'disabled'}>${I('download', 18)} Download configuration + profile (.zip)</button><p class="tiny muted">The files you uploaded. Nothing is sent to the backend.</p>
        <div class="row wrap mt-s"><button class="btn sm" data-act="bundleDl" data-slot="config" ${b.config ? '' : 'disabled'}>${I('download', 14)} generation_config.json</button><button class="btn sm" data-act="bundleDl" data-slot="profile" ${b.profile ? '' : 'disabled'}>${I('download', 14)} profile.json</button></div></div>
    </div></section>
  </div>`;
};

/* ---------- step 6: what the backend returned ---------- */
SF.bundleStep6HTML = () => {
  const b = SF.bundleState(); const r = b.result;
  if (!r) return SF.h.empty('zap', 'Nothing generated yet', 'Go back to the review step to send the files.', '<button class="btn primary sm" data-act="goStep" data-step="5">Review and generate</button>');
  const ok = r.status === 'PASS';
  return `<div class="narrow">
    <h2 class="title">Your dataset is ready</h2>
    <p class="subtitle">Generated and checked by the backend · run <span class="mono">${esc(r.run_id || '')}</span> · ${esc(String(r.seconds))}s</p>
    <section class="section"><div class="row between"><div class="row"><span class="chip ${ok ? 'green' : 'coral'}">${esc(r.status)}</span><span class="small muted">${r.files.length} files written</span></div>
      <button class="btn primary" data-act="bundleDlResult">${I('download', 15)} Download complete bundle (.zip)</button></div></section>
    <section class="section"><h3 class="sec mb">What happened</h3><ol class="small" style="margin:0;padding-left:20px">${r.steps.map((s) => `<li>${esc(s)}</li>`).join('')}</ol>
      ${r.notes.length ? `<h3 class="sub mt">Notes</h3>${r.notes.map((n) => `<div class="callout warn mb-s">${I('info', 14)}<div class="small">${esc(n)}</div></div>`).join('')}` : ''}</section>
    <section class="section"><details class="collapse"><summary>${I('chevR', 14, 'class="chev"')} Files in the bundle <span class="small muted" style="font-weight:400">· ${r.files.length}</span></summary><div class="cbody"><div class="table-wrap" style="max-height:320px"><table class="tbl"><tbody>
      ${r.files.map((f) => `<tr><td class="mono small">output/${esc(f.path)}</td><td class="num small">${SF.bytes(f.bytes)}</td></tr>`).join('')}</tbody></table></div></div></details></section>
    <section class="section"><h3 class="sub mb-s">Configuration used</h3>
      ${[['config', 'Generation configuration'], ['profile', 'Error profile']].filter(([k]) => b[k]).map(([k, label]) => `<div class="art"><span class="ft" style="background:${k === 'config' ? 'var(--amber-soft)' : 'var(--coral-soft)'}">JSON</span><div class="grow"><div class="small" style="font-weight:600">${label}</div><div class="tiny muted mono">${esc(b[k].name)} · ${SF.bytes(b[k].size)}</div></div><button class="icon-btn sm" data-act="bundleDl" data-slot="${k}" aria-label="Download ${SF.attr(b[k].name)}">${I('download', 14)}</button></div>`).join('')}
      <p class="tiny muted" style="margin:8px 0 0">Exactly the files that were sent for this dataset.</p></section>
  </div>`;
};

/* ---------- actions ---------- */
Object.assign(SF.act, {
  bundleFormat: (el) => { const b = SF.bundleState(); b.formats = SF.toggleFormatList(bundleFormats(b), el.dataset.val, el.checked).join(','); SF.touch(); SF.render(); },
  bundleAllFormats: (el) => { const b = SF.bundleState(); b.formats = el.checked ? allowedFormats(b.config && b.config.data, b).join(',') : ''; SF.touch(); SF.render(); },
  bundlePick: (el) => { [...(el.files || [])].forEach((f) => readInto(el.dataset.slot, f)); el.value = ''; },
  bundleRemove: (el) => { const b = SF.bundleState(); const s = el.dataset.slot; if (s === 'schemas') b.schemas.splice(+el.dataset.i, 1); else b[s] = null; b.result = null; b.error = null; SF.bundleCheckAll(); SF.touch(); SF.render(); },
  bundleDl: (el) => { const r = SF.bundleState()[el.dataset.slot]; if (r) SF.download(r.name, r.text, 'application/json'); },
  bundleDlZip: () => { const b = SF.bundleState(); const files = [b.config, b.profile].filter(Boolean).map((r) => ({ name: r.name, content: r.text })); SF.download(`${SF.projectSlug(W().project.name)}_generation_config.zip`, SF.zip(files)); SF.toast('Configuration and profile downloaded as a zip'); },
  bundleDlResult: () => { const r = SF.bundleState().result; if (r) SF.backend.download(r.download, `synthforge_${r.run_id}.zip`); },
  submitBundle: async () => {
    const w = W(); const b = SF.bundleState(w); const v = SF.bundleCheck();
    if (!v.ok) { SF.toast(v.msg, 'error'); return; }
    b.error = null;
    SF.modal({ title: 'Sending to the backend', locked: true, html: `<p class="small muted" style="margin:0 0 12px">Sending the config, ${b.schemas.length} schema file(s)${b.profile ? ' and the profile' : ''} together. The backend converts the schemas, generates the data, adds the defects and checks every one of them.</p><div class="mono small">POST ${esc(SF.backend.base())}/runs</div><div class="bigbar mt"><i style="width:35%" class="indet"></i></div>` });
    let res, data;
    try { res = await fetch(SF.backend.base() + '/runs', { method: 'POST', body: sendFormData(b), headers: { Accept: 'application/json' } }); }
    catch (e) { b.error = 'The backend could not be reached.'; SF.state.ui.modal = null; SF.render(); return; }
    try { data = await res.json(); } catch (e) { data = null; }
    SF.state.ui.modal = null;
    if (!res.ok || !data || !data.run_id) {
      b.error = (data && data.message) || `The backend answered HTTP ${res.status}.`;
      SF.touch(); SF.render(); window.scrollTo({ top: 0 });
      SF.modal({ title: 'The backend refused these files', html: `<div class="callout err">${I('alert', 16)}<div>${esc(b.error)}</div></div><p class="small muted">Fix the file it names and try again. Nothing was generated.</p>`, actions: [{ label: 'Back to the files', fn: () => { SF.state.ui.modal = null; w.step = 1; SF.render(); } }, { label: 'Close', cls: 'primary', fn: SF.closeModal }] });
      return;
    }
    b.result = data; w.step = 6; w.maxStep = 6;
    SF.api.logActivity('generation', `Generated run ${data.run_id} from uploaded files`, w.project.name);
    SF.touch(); SF.render(); window.scrollTo({ top: 0 }); SF.toast(`Dataset ready: ${data.status}`);
  },
});

/* drag and drop onto the bundle slots */
document.addEventListener('dragover', (e) => { const z = e.target.closest && e.target.closest('[data-bdrop]'); if (z) { e.preventDefault(); z.classList.add('over'); } });
document.addEventListener('dragleave', (e) => { const z = e.target.closest && e.target.closest('[data-bdrop]'); if (z) z.classList.remove('over'); });
document.addEventListener('drop', (e) => { const z = e.target.closest && e.target.closest('[data-bdrop]'); if (!z) return; e.preventDefault(); z.classList.remove('over'); [...(e.dataTransfer.files || [])].slice(0, z.dataset.bdrop === 'schemas' ? 20 : 1).forEach((f) => readInto(z.dataset.bdrop, f)); });
}
