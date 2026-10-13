// =============================================================================
//  Settings page logic — Tableau connection + visual portal group builder.
//
//  Model:
//    CATALOG = { workbooks:[{id,name,project,views:[{id,name,viz_url,content_url}]}],
//                datasources:[{id,content_url,name,project,type,description,has_extracts}],
//                projects:[...], synced_at }
//    GROUPS  = [{ id, name, icon,
//                 dashboards:[{id,name,viz_url,toolbar,icon,datasource_id}],
//                 datasource_ids:[luid,...] }]
//  GROUPS reference CATALOG content by LUID; the portal hydrates them server-side.
// =============================================================================

const $ = (id) => document.getElementById(id);

let CATALOG = { workbooks: [], datasources: [], projects: [], synced_at: '' };
let GROUPS = [];
let activeGroupId = null;
let catalogTab = 'views'; // 'views' | 'datasources'
let catalogSort = { key: 'name', dir: 1 };   // spreadsheet sort state
let catalogSelected = new Set();              // checked catalog row ids (per tab)

// A short unique id for new groups.
function uid(prefix) {
    const rnd = (crypto && crypto.randomUUID)
        ? crypto.randomUUID().slice(0, 8)
        : Math.random().toString(36).slice(2, 10);
    return `${prefix}-${rnd}`;
}

function showBanner(message, ok = true) {
    const el = $('banner');
    el.textContent = message;
    el.className = 'settings-banner ' + (ok ? 'banner-ok' : 'banner-error');
    el.style.display = 'block';
}

function setFieldValue(id, value) {
    const el = $(id);
    if (el) el.value = value == null ? '' : value;
}

// Mirror the server-side derivation: server URL + the embedding API module path.
const EMBEDDING_API_PATH = '/javascripts/api/tableau.embedding.3.latest.min.js';

function updateEmbeddingPreview() {
    const base = ($('server_url').value || '').trim().replace(/\/+$/, '');
    $('embedding_api_preview').textContent = base ? base + EMBEDDING_API_PATH : '—';
}

// -----------------------------
// Load current settings + catalog
// -----------------------------
async function loadSettings() {
    try {
        const res = await fetch('/api/settings');
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const s = await res.json();

        setFieldValue('server_url', s.tableau?.server_url);
        setFieldValue('site_content_url', s.tableau?.site_content_url);
        setFieldValue('site_name', s.tableau?.site_name);
        updateEmbeddingPreview();

        setFieldValue('client_id', s.connected_app?.client_id);
        setFieldValue('secret_id', s.connected_app?.secret_id);

        const secretSet = !!s.connected_app?.secret_value_set;
        $('secret_value').placeholder = secretSet ? '•••••••• (stored — leave blank to keep)' : 'Enter secret value';
        $('secret_hint').textContent = secretSet
            ? 'A secret is stored server-side. Leave blank to keep it, or type a new value to replace it.'
            : 'Stored server-side only. No secret is currently set.';

        setFieldValue('embedding_username', s.jwt?.embedding_username);
        setFieldValue('scopes', (s.jwt?.scopes || []).join(', '));
        setFieldValue('token_lifetime_seconds', s.jwt?.token_lifetime_seconds ?? 600);

        setFieldValue('brand_title', s.portal?.brand?.title);
        await loadExamples(s.portal?.public_example);

        // Normalize groups into the editable model.
        GROUPS = (s.portal?.groups ?? []).map(normalizeGroup);
        if (GROUPS.length) activeGroupId = GROUPS[0].id;
    } catch (err) {
        showBanner('Could not load settings: ' + err.message, false);
    }

    // Catalog is a separate endpoint (the superset the builder draws from).
    try {
        const cres = await fetch('/api/catalog');
        if (cres.ok) CATALOG = await cres.json();
    } catch (_) { /* non-fatal — builder still works, just empty catalog */ }

    renderSyncMeta();
    renderProjectFilter();
    renderGroups();
    renderCatalog();
    syncGroupsJson();

    const active = findGroup(activeGroupId);
    if (active) $('catalogTargetHint').textContent = `Adds to “${active.name}”.`;
}

// ── Example builder ─────────────────────────────────────────────────────────
// Full example configs, edited in place. Persisted as portal.examples on save.
let EXAMPLES = [];
const AGG_OPTIONS = ['SUM', 'AVG', 'COUNT', 'COUNTD', 'MIN', 'MAX', 'MEDIAN'];
const FORMAT_OPTIONS = ['int', 'pct', 'float', 'raw'];
const _fieldCache = {};   // datasource content_url -> [captions]

function slugify(s) {
    return (s || '').toLowerCase().trim().replace(/[^a-z0-9]+/g, '_').replace(/^_+|_+$/g, '') || 'example';
}

// Load full example configs (seed-aware) and populate the default-selector.
async function loadExamples(selectedKey) {
    try {
        const res = await fetch('/api/examples/full');
        EXAMPLES = res.ok ? ((await res.json()).examples || []) : [];
    } catch (_) { EXAMPLES = []; }
    renderExamples();
    renderExampleSelector(selectedKey);
}

function renderExampleSelector(selectedKey) {
    const sel = $('public_example');
    if (!sel) return;
    const prev = selectedKey || sel.value;
    sel.innerHTML = EXAMPLES
        .filter((e) => e.key)
        .map((e) => `<option value="${escAttr(e.key)}">${escHtml(e.label || e.key)}</option>`)
        .join('');
    if (prev && EXAMPLES.some((e) => e.key === prev)) sel.value = prev;
}

// Fetch a datasource's VDS field captions into a shared <datalist>, cached.
async function ensureFields(contentUrl) {
    if (!contentUrl || _fieldCache[contentUrl]) return;
    _fieldCache[contentUrl] = [];   // mark in-flight so we don't refetch
    try {
        const res = await fetch(`/api/vds/fields?datasource=${encodeURIComponent(contentUrl)}`);
        if (res.ok) _fieldCache[contentUrl] = ((await res.json()).fields || []).map((f) => f.caption);
    } catch (_) { /* leave empty; field inputs still accept free text */ }
    refreshFieldDatalists();
}

function refreshFieldDatalists() {
    document.querySelectorAll('#examplesList datalist[data-ds]').forEach((dl) => {
        const caps = _fieldCache[dl.dataset.ds] || [];
        dl.innerHTML = caps.map((c) => `<option value="${escAttr(c)}"></option>`).join('');
    });
}

function dsOptionsHtml(selected) {
    const dss = (CATALOG.datasources || []);
    return '<option value="">— datasource —</option>' + dss.map((d) =>
        `<option value="${escAttr(d.content_url)}" ${d.content_url === selected ? 'selected' : ''}>${escHtml(d.name || d.content_url)}</option>`
    ).join('');
}

function optSel(list, val) {
    return list.map((o) => `<option value="${escAttr(o)}" ${o === val ? 'selected' : ''}>${escHtml(o)}</option>`).join('');
}

// One stat-card row, shape depends on source.
function statRowHtml(ex, si) {
    const s = ex.stats[si] || {};
    const src = s.source || 'static';
    const dlId = `dl-${ex.key}-${si}`;
    let body = '';
    if (src === 'static') {
        body = `<input type="text" data-path="stats.${si}.value" value="${escAttr(s.value || '')}" placeholder="value e.g. $12.4B">`;
    } else if (src === 'vds') {
        body = `
            <select data-path="stats.${si}.datasource" class="ex-ds">${dsOptionsHtml(s.datasource)}</select>
            <input type="text" list="${dlId}" data-path="stats.${si}.field" value="${escAttr(s.field || '')}" placeholder="field">
            <select data-path="stats.${si}.agg">${optSel(AGG_OPTIONS, s.agg || 'SUM')}</select>
            <select data-path="stats.${si}.format">${optSel(FORMAT_OPTIONS, s.format || 'int')}</select>
            <datalist id="${dlId}" data-ds="${escAttr(s.datasource || '')}"></datalist>`;
    } else { // vds_ratio
        const n = s.numerator || {}, d = s.denominator || {};
        body = `
            <select data-path="stats.${si}.datasource" class="ex-ds">${dsOptionsHtml(s.datasource)}</select>
            <input type="text" list="${dlId}" data-path="stats.${si}.numerator.field" value="${escAttr(n.field || '')}" placeholder="numerator field">
            <select data-path="stats.${si}.numerator.agg">${optSel(AGG_OPTIONS, n.agg || 'SUM')}</select>
            <input type="text" list="${dlId}" data-path="stats.${si}.denominator.field" value="${escAttr(d.field || '')}" placeholder="denominator field">
            <select data-path="stats.${si}.denominator.agg">${optSel(AGG_OPTIONS, d.agg || 'SUM')}</select>
            <select data-path="stats.${si}.format">${optSel(FORMAT_OPTIONS, s.format || 'pct')}</select>
            <datalist id="${dlId}" data-ds="${escAttr(s.datasource || '')}"></datalist>`;
    }
    return `<div class="ex-stat">
        <input type="text" data-path="stats.${si}.label" value="${escAttr(s.label || '')}" placeholder="card label">
        <select data-path="stats.${si}.source">${optSel(['static', 'vds', 'vds_ratio'], src)}</select>
        ${body}
        <button type="button" class="ex-del" data-del="stat" data-si="${si}" title="Remove card">✕</button>
    </div>`;
}

// Suggestions returned by /api/example/suggest, keyed by example key. Rendered
// as a checklist under the card until the user adds or dismisses them.
const _suggestCache = {};

function suggestPanelHtml(ex) {
    const sg = _suggestCache[ex.key];
    if (!sg) return '';
    const statItems = (sg.stats || []).map((s, i) =>
        `<label class="sg-item"><input type="checkbox" data-sg="stat" data-i="${i}" checked>
            ${escHtml(s.label)} <span class="hint">${escHtml(s.agg)}(${escHtml(s.field)})</span></label>`
    ).join('');
    const filterItems = (sg.filters || []).map((f, i) =>
        `<label class="sg-item"><input type="checkbox" data-sg="filter" data-i="${i}" checked>
            ${escHtml(f.label)} <span class="hint">${(f.options || []).length} values</span></label>`
    ).join('');
    const anySrc = sg.all_datasources && sg.all_datasources.length > 1
        ? ` <span class="hint">(from ${escHtml(sg.datasource_name || sg.datasource)}; ${sg.all_datasources.length} datasources available)</span>` : '';
    return `<div class="ex-suggest">
        <div class="ex-sub-head">Suggestions${anySrc}
            <button type="button" class="ex-del" data-action="dismiss-suggest">dismiss</button></div>
        ${statItems ? `<div class="sg-group"><em>Stat cards</em>${statItems}</div>` : ''}
        ${filterItems ? `<div class="sg-group"><em>Filters</em>${filterItems}</div>` : ''}
        ${(statItems || filterItems)
            ? `<button type="button" class="reset-btn" data-action="add-suggested"><i class="fa-solid fa-plus"></i> Add selected</button>`
            : '<span class="hint">No suggestions found for this viz.</span>'}
    </div>`;
}

async function suggestForExample(card) {
    const ex = EXAMPLES[Number(card.dataset.ex)];
    const status = card.querySelector('[data-suggest-status]');
    if (!ex.viz_url) { if (status) status.textContent = 'Enter a Viz URL first.'; return; }
    if (status) status.textContent = 'Analyzing viz…';
    try {
        const res = await fetch('/api/example/suggest', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ viz_url: ex.viz_url }),
        });
        const body = await res.json();
        if (!res.ok) throw new Error(body.detail || `HTTP ${res.status}`);
        _suggestCache[ex.key] = body;
        renderExamples();
    } catch (err) {
        if (status) status.textContent = '✗ ' + err.message;
    }
}

// Append checked suggestions to the example, then clear the panel.
function addSuggested(card) {
    const ex = EXAMPLES[Number(card.dataset.ex)];
    const sg = _suggestCache[ex.key];
    if (!sg) return;
    ex.stats = ex.stats || [];
    ex.filters = ex.filters || [];
    const existingStats = new Set(ex.stats.map((s) => `${s.field}|${s.agg}`));
    const existingFilters = new Set(ex.filters.map((f) => f.field));
    card.querySelectorAll('.ex-suggest input[data-sg]:checked').forEach((cb) => {
        const i = Number(cb.dataset.i);
        if (cb.dataset.sg === 'stat') {
            const s = sg.stats[i];
            if (s && !existingStats.has(`${s.field}|${s.agg}`)) ex.stats.push({ ...s });
        } else {
            const f = sg.filters[i];
            if (f && !existingFilters.has(f.field)) ex.filters.push({ ...f, options: [...(f.options || [])] });
        }
    });
    delete _suggestCache[ex.key];
    renderExamples();
}

function exampleCardHtml(ex, i) {
    const v = ex.viz || {};
    return `<div class="ex-card" data-ex="${i}">
        <div class="ex-card-head">
            <strong>${escHtml(ex.label || ex.key)}</strong>
            <span class="hint">/example?key=${escHtml(ex.key)}</span>
            <button type="button" class="ex-del" data-del="example" title="Delete example">Delete</button>
        </div>
        <div class="ex-grid">
            <label>Label<input type="text" data-path="label" value="${escAttr(ex.label || '')}"></label>
            <label>Icon (FontAwesome)<input type="text" data-path="icon" value="${escAttr(ex.icon || '')}" placeholder="fa-chart-column"></label>
            <label>Title<input type="text" data-path="title" value="${escAttr(ex.title || '')}"></label>
            <label>Subtitle<input type="text" data-path="subtitle" value="${escAttr(ex.subtitle || '')}"></label>
            <label>Primary color<input type="color" data-path="theme.primary" value="${escAttr(ex.theme?.primary || '#1a4480')}"></label>
            <label>Accent color<input type="color" data-path="theme.accent" value="${escAttr(ex.theme?.accent || '#f9c642')}"></label>
        </div>
        <label>Viz URL<input type="text" data-path="viz_url" value="${escAttr(ex.viz_url || '')}" placeholder="https://…/views/Workbook/View"></label>
        <div class="ex-suggest-bar">
            <button type="button" class="reset-btn" data-action="suggest">
                <i class="fa-solid fa-wand-magic-sparkles"></i> Suggest cards &amp; filters from viz
            </button>
            <span class="hint" data-suggest-status></span>
        </div>
        ${suggestPanelHtml(ex)}
        <div class="ex-grid">
            <label>Width<input type="text" data-path="viz.width" value="${escAttr(v.width ?? 'full')}" placeholder="full or 1300"></label>
            <label>Height<input type="number" data-path="viz.height" value="${escAttr(v.height ?? 700)}"></label>
            <label>Toolbar<select data-path="viz.toolbar">${optSel(['bottom', 'top', 'hidden'], v.toolbar || 'bottom')}</select></label>
            <label class="ex-check"><input type="checkbox" data-path="viz.hide_tabs" ${v.hide_tabs ? 'checked' : ''}> Hide tabs</label>
        </div>
        <div class="ex-sub">
            <div class="ex-sub-head">Stat cards <button type="button" class="reset-btn ex-add" data-add="stat">+ card</button></div>
            <div class="ex-stats">${(ex.stats || []).map((_, si) => statRowHtml(ex, si)).join('')}</div>
        </div>
        <div class="ex-sub">
            <div class="ex-sub-head">Filters <button type="button" class="reset-btn ex-add" data-add="filter">+ filter</button></div>
            <div class="ex-filters">${(ex.filters || []).map((f, fi) => filterRowHtml(f, fi)).join('')}</div>
        </div>
    </div>`;
}

function filterRowHtml(f, fi) {
    return `<div class="ex-filter">
        <input type="text" data-path="filters.${fi}.label" value="${escAttr(f.label || '')}" placeholder="label">
        <input type="text" data-path="filters.${fi}.field" value="${escAttr(f.field || '')}" placeholder="workbook field name">
        <input type="text" data-path="filters.${fi}.options" value="${escAttr((f.options || []).map((o) => (typeof o === 'string' ? o : o.value)).join(', '))}" placeholder="comma,separated,values">
        <button type="button" class="ex-del" data-del="filter" data-fi="${fi}" title="Remove filter">✕</button>
    </div>`;
}

function renderExamples() {
    const host = $('examplesList');
    if (!host) return;
    host.innerHTML = EXAMPLES.map((ex, i) => exampleCardHtml(ex, i)).join('');
    // Kick off field lookups for any datasource already referenced.
    EXAMPLES.forEach((ex) => (ex.stats || []).forEach((s) => { if (s.datasource) ensureFields(s.datasource); }));
    syncExamplesJson();
}

// Write a value into EXAMPLES[i] by dotted path (arrays index numerically).
function setByPath(obj, path, value) {
    const parts = path.split('.');
    let cur = obj;
    for (let k = 0; k < parts.length - 1; k++) {
        const p = parts[k];
        if (cur[p] == null) cur[p] = /^\d+$/.test(parts[k + 1]) ? [] : {};
        cur = cur[p];
    }
    cur[parts[parts.length - 1]] = value;
}

function syncExamplesJson() {
    const ta = $('examples_json');
    if (ta) ta.value = JSON.stringify(EXAMPLES, null, 2);
}

// Field edits (text/number/color/select). Some changes reshape the card.
function onExamplesInput(e) {
    const card = e.target.closest('.ex-card');
    if (!card) return;
    const ex = EXAMPLES[Number(card.dataset.ex)];
    if (!ex) return;
    const path = e.target.dataset.path;
    if (!path) return;

    let value = e.target.type === 'checkbox' ? e.target.checked : e.target.value;
    if (path === 'viz.height') value = Number(value) || 0;
    if (path.endsWith('.options')) {
        value = value.split(',').map((s) => s.trim()).filter(Boolean);
    }
    setByPath(ex, path, value);

    // Source or datasource changes reshape the row → re-render the whole card.
    if (path.endsWith('.source') || path.endsWith('.datasource')) {
        if (path.endsWith('.datasource')) ensureFields(value);
        card.outerHTML = exampleCardHtml(ex, Number(card.dataset.ex));
        refreshFieldDatalists();
    }
    if (path === 'label') {   // keep default-selector labels fresh
        const opt = $('public_example').querySelector(`option[value="${CSS.escape(ex.key)}"]`);
        if (opt) opt.textContent = value || ex.key;
    }
    syncExamplesJson();
}

// Add/remove cards, filters, and whole examples.
function onExamplesClick(e) {
    const btn = e.target.closest('button');
    if (!btn) return;
    const card = e.target.closest('.ex-card');

    // Suggestion actions short-circuit (they manage their own re-render).
    if (card && btn.dataset.action === 'suggest') { suggestForExample(card); return; }
    if (card && btn.dataset.action === 'add-suggested') { addSuggested(card); return; }
    if (card && btn.dataset.action === 'dismiss-suggest') {
        delete _suggestCache[EXAMPLES[Number(card.dataset.ex)].key];
        renderExamples();
        return;
    }

    if (btn.dataset.add === 'stat' && card) {
        const ex = EXAMPLES[Number(card.dataset.ex)];
        ex.stats = ex.stats || [];
        ex.stats.push({ label: 'New metric', source: 'static', value: '' });
    } else if (btn.dataset.add === 'filter' && card) {
        const ex = EXAMPLES[Number(card.dataset.ex)];
        ex.filters = ex.filters || [];
        ex.filters.push({ id: uid('flt'), label: '', field: '', options: [] });
    } else if (btn.dataset.del === 'stat' && card) {
        EXAMPLES[Number(card.dataset.ex)].stats.splice(Number(btn.dataset.si), 1);
    } else if (btn.dataset.del === 'filter' && card) {
        EXAMPLES[Number(card.dataset.ex)].filters.splice(Number(btn.dataset.fi), 1);
    } else if (btn.dataset.del === 'example' && card) {
        const ex = EXAMPLES[Number(card.dataset.ex)];
        if (!confirm(`Delete example “${ex.label || ex.key}”?`)) return;
        EXAMPLES.splice(Number(card.dataset.ex), 1);
    } else {
        return;
    }
    renderExamples();
    renderExampleSelector();
}

function addExample() {
    const name = $('newExampleName').value.trim();
    if (!name) { $('newExampleName').focus(); return; }
    let key = slugify(name);
    while (EXAMPLES.some((e) => e.key === key)) key += '_1';
    EXAMPLES.push({
        key, label: name, icon: 'fa-chart-column', title: name, subtitle: '',
        theme: { primary: '#1a4480', accent: '#f9c642' },
        viz_url: '', viz: { width: 'full', height: 700, toolbar: 'bottom', hide_tabs: true },
        stats: [], filters: [],
    });
    $('newExampleName').value = '';
    renderExamples();
    renderExampleSelector();
}

// Advanced JSON textarea → model (on blur).
function parseExamplesJson() {
    const el = $('examples_error');
    try {
        const parsed = JSON.parse($('examples_json').value.trim() || '[]');
        if (!Array.isArray(parsed)) throw new Error('Examples must be a JSON array');
        EXAMPLES = parsed;
        el.style.display = 'none';
        renderExamples();
        renderExampleSelector();
    } catch (err) {
        el.textContent = 'Invalid examples JSON: ' + err.message;
        el.style.display = 'block';
    }
}

function normalizeGroup(g) {
    return {
        id: g.id || uid('grp'),
        name: g.name || 'Untitled group',
        icon: g.icon || 'fa-layer-group',
        dashboards: (g.dashboards || []).map((d) => ({
            id: d.id,
            name: d.name || d.id,
            viz_url: d.viz_url || '',
            toolbar: d.toolbar || 'hidden',
            icon: d.icon || 'fa-chart-column',
            datasource_id: d.datasource_id || '',
        })),
        datasource_ids: (g.datasource_ids || []).slice(),
    };
}

// -----------------------------
// Sync catalog from Tableau
// -----------------------------
async function syncFromTableau() {
    const result = $('syncResult');
    const btn = $('syncBtn');
    result.textContent = 'Syncing…';
    result.className = 'settings-test-result';
    btn.disabled = true;
    try {
        const res = await fetch('/api/catalog/sync', { method: 'POST' });
        const body = await res.json();
        if (!res.ok) throw new Error(body.detail || `HTTP ${res.status}`);
        CATALOG = body.catalog || CATALOG;
        result.textContent =
            `✓ Synced ${body.workbook_count} workbooks, ${body.view_count} views, ` +
            `${body.datasource_count} data sources across ${body.project_count} projects`;
        result.classList.add('test-ok');
        renderSyncMeta();
        renderProjectFilter();
        renderCatalog();
    } catch (err) {
        result.textContent = '✗ ' + err.message;
        result.classList.add('test-error');
    } finally {
        btn.disabled = false;
    }
}

function renderSyncMeta() {
    const meta = $('syncMeta');
    if (!meta) return;
    if (CATALOG.synced_at) {
        const when = String(CATALOG.synced_at).replace('T', ' ').replace(/(\+00:00|Z)$/, ' UTC');
        meta.textContent = `Last synced: ${when}`;
    } else {
        meta.textContent = 'Not synced yet';
    }
}

// -----------------------------
// Project filter dropdown
// -----------------------------
function renderProjectFilter() {
    const sel = $('catalogProject');
    const prev = sel.value;
    const projects = CATALOG.projects || [];
    sel.innerHTML = '<option value="">All projects</option>' +
        projects.map((p) => `<option value="${escAttr(p)}">${escHtml(p)}</option>`).join('');
    if (projects.includes(prev)) sel.value = prev;
}

// -----------------------------
// Groups column
// -----------------------------
function renderGroups() {
    const list = $('groupsList');
    $('groupsCount').textContent = String(GROUPS.length);
    list.innerHTML = '';

    if (!GROUPS.length) {
        list.innerHTML = `<div class="builder-empty">No groups yet. Name one above and click <strong>Add</strong>.</div>`;
        return;
    }

    GROUPS.forEach((g) => {
        const card = document.createElement('div');
        card.className = 'group-card' + (g.id === activeGroupId ? ' active' : '');
        card.dataset.gid = g.id;

        const dsOptions = datasourceOptionsHtml();

        const dashRows = g.dashboards.map((d) => `
            <div class="assigned-item" data-did="${escAttr(d.id)}">
              <span class="ai-icon"><i class="fa-solid ${escAttr(d.icon || 'fa-chart-column')}"></i></span>
              <span class="ai-name" title="${escAttr(d.name)}">${escHtml(d.name)}</span>
              <select class="ai-ds" data-role="link-ds" title="Link a data source (enables Explore Data)">
                <option value="">— no linked data —</option>
                ${dsOptions}
              </select>
              <button type="button" class="ai-del" data-role="del-dash" title="Remove">
                <i class="fa-solid fa-xmark"></i>
              </button>
            </div>`).join('');

        const dsRows = g.datasource_ids.map((id) => {
            const ds = findDs(id);
            const name = ds ? ds.name : id;
            return `
            <div class="assigned-item" data-dsid="${escAttr(id)}">
              <span class="ai-icon"><i class="fa-solid fa-database"></i></span>
              <span class="ai-name" title="${escAttr(name)}">${escHtml(name)}</span>
              <button type="button" class="ai-del" data-role="del-ds" title="Remove">
                <i class="fa-solid fa-xmark"></i>
              </button>
            </div>`;
        }).join('');

        card.innerHTML = `
          <div class="group-card-head" data-role="select-group">
            <input class="g-icon-pick" data-role="group-icon" value="${escAttr(g.icon)}" title="Font Awesome icon class, e.g. fa-chart-line">
            <input class="g-name" data-role="group-name" value="${escAttr(g.name)}">
            ${g.id === activeGroupId ? '<span class="g-active-badge">Active</span>' : ''}
            <button type="button" class="g-del" data-role="del-group" title="Delete group">
              <i class="fa-solid fa-trash"></i>
            </button>
          </div>
          <div class="group-card-body">
            <div class="group-sub">Dashboards (${g.dashboards.length})</div>
            ${dashRows || '<div class="builder-empty" style="padding:10px;">No dashboards — add views from the catalog →</div>'}
            <div class="group-sub">Data Sources (${g.datasource_ids.length})</div>
            ${dsRows || '<div class="builder-empty" style="padding:10px;">No data sources — add from the catalog →</div>'}
          </div>
        `;
        list.appendChild(card);

        // Pre-select linked datasource in each dashboard's dropdown.
        card.querySelectorAll('.assigned-item[data-did]').forEach((row) => {
            const did = row.dataset.did;
            const dash = g.dashboards.find((x) => x.id === did);
            const sel = row.querySelector('[data-role="link-ds"]');
            if (dash && sel) sel.value = dash.datasource_id || '';
        });
    });
}

function datasourceOptionsHtml() {
    return (CATALOG.datasources || [])
        .map((ds) => `<option value="${escAttr(ds.id)}">${escHtml(ds.name || ds.id)}</option>`)
        .join('');
}

// Delegated events on the groups list.
$('groupsList').addEventListener('click', (e) => {
    const card = e.target.closest('.group-card');
    if (!card) return;
    const g = findGroup(card.dataset.gid);
    if (!g) return;

    if (e.target.closest('[data-role="del-group"]')) {
        e.stopPropagation();
        GROUPS = GROUPS.filter((x) => x.id !== g.id);
        if (activeGroupId === g.id) activeGroupId = GROUPS[0]?.id || null;
        renderGroups(); renderCatalog(); syncGroupsJson();
        return;
    }
    if (e.target.closest('[data-role="del-dash"]')) {
        const did = e.target.closest('.assigned-item').dataset.did;
        g.dashboards = g.dashboards.filter((d) => d.id !== did);
        renderGroups(); renderCatalog(); syncGroupsJson();
        return;
    }
    if (e.target.closest('[data-role="del-ds"]')) {
        const dsid = e.target.closest('.assigned-item').dataset.dsid;
        g.datasource_ids = g.datasource_ids.filter((x) => x !== dsid);
        renderGroups(); renderCatalog(); syncGroupsJson();
        return;
    }
    // Selecting the group as the active add-target.
    if (e.target.closest('[data-role="select-group"]') &&
        !e.target.closest('input') && !e.target.closest('select')) {
        activeGroupId = g.id;
        renderGroups(); renderCatalog();
        const hint = $('catalogTargetHint');
        hint.textContent = `Adds to “${g.name}”.`;
        hint.style.color = '';
    }
});

// Input/change (rename, icon, link datasource).
$('groupsList').addEventListener('change', (e) => handleGroupFieldChange(e));
$('groupsList').addEventListener('input', (e) => {
    if (e.target.matches('[data-role="group-name"], [data-role="group-icon"]')) {
        handleGroupFieldChange(e, /*live*/true);
    }
});

function handleGroupFieldChange(e, live) {
    const card = e.target.closest('.group-card');
    if (!card) return;
    const g = findGroup(card.dataset.gid);
    if (!g) return;

    if (e.target.matches('[data-role="group-name"]')) {
        g.name = e.target.value;
        if (!live) { renderGroups(); }
        syncGroupsJson();
    } else if (e.target.matches('[data-role="group-icon"]')) {
        g.icon = e.target.value.trim() || 'fa-layer-group';
        syncGroupsJson();
    } else if (e.target.matches('[data-role="link-ds"]')) {
        const did = e.target.closest('.assigned-item').dataset.did;
        const dash = g.dashboards.find((d) => d.id === did);
        if (dash) dash.datasource_id = e.target.value;
        syncGroupsJson();
    }
}

$('addGroupBtn').addEventListener('click', () => {
    const nameInput = $('newGroupName');
    const name = nameInput.value.trim() || `Group ${GROUPS.length + 1}`;
    const g = { id: uid('grp'), name, icon: 'fa-layer-group', dashboards: [], datasource_ids: [] };
    GROUPS.push(g);
    activeGroupId = g.id;
    nameInput.value = '';
    renderGroups(); renderCatalog(); syncGroupsJson();
    const hint = $('catalogTargetHint');
    hint.textContent = `Adds to “${name}”.`;
    hint.style.color = '';
});
$('newGroupName').addEventListener('keydown', (e) => {
    if (e.key === 'Enter') { e.preventDefault(); $('addGroupBtn').click(); }
});

// -----------------------------
// Catalog column — spreadsheet-style table
// -----------------------------
document.querySelectorAll('.catalog-tab').forEach((t) => {
    t.addEventListener('click', () => {
        if (catalogTab === t.dataset.cat) return;
        catalogTab = t.dataset.cat;
        catalogSelected.clear();               // selection is per-tab
        catalogSort = { key: 'name', dir: 1 }; // reset sort on tab switch
        document.querySelectorAll('.catalog-tab').forEach((x) =>
            x.classList.toggle('active', x === t));
        renderCatalog();
    });
});
$('catalogSearch').addEventListener('input', renderCatalog);
$('catalogProject').addEventListener('change', renderCatalog);
$('catalogAddSelected').addEventListener('click', addSelectedToGroup);

// Column definitions per tab: {key, label, sortable, class}
const CATALOG_COLUMNS = {
    views: [
        { key: 'name', label: 'View', sortable: true },
        { key: 'workbook', label: 'Workbook', sortable: true },
        { key: 'project', label: 'Project', sortable: true },
    ],
    datasources: [
        { key: 'name', label: 'Data Source', sortable: true },
        { key: 'type', label: 'Type', sortable: true },
        { key: 'project', label: 'Project', sortable: true },
    ],
};

// Flatten the catalog into filtered, sorted rows for the active tab.
function catalogRows() {
    const q = ($('catalogSearch').value || '').toLowerCase();
    const proj = $('catalogProject').value;
    let rows;

    if (catalogTab === 'views') {
        rows = [];
        (CATALOG.workbooks || []).forEach((wb) => {
            if (proj && (wb.project || '') !== proj) return;
            (wb.views || []).forEach((v) => {
                rows.push({
                    id: v.id,
                    kind: 'view',
                    name: v.name || v.id,
                    workbook: wb.name || '',
                    project: wb.project || '',
                    viz_url: v.viz_url || '',
                    wb_id: wb.id,
                });
            });
        });
    } else {
        rows = (CATALOG.datasources || []).filter((ds) => !proj || (ds.project || '') === proj)
            .map((ds) => ({
                id: ds.id,
                kind: 'ds',
                name: ds.name || ds.id,
                type: ds.type || '',
                project: ds.project || 'No project',
                has_extracts: !!ds.has_extracts,
                description: ds.description || '',
            }));
    }

    if (q) {
        rows = rows.filter((r) => {
            const hay = catalogTab === 'views'
                ? `${r.name} ${r.workbook} ${r.project}`
                : `${r.name} ${r.type} ${r.project} ${r.description}`;
            return hay.toLowerCase().includes(q);
        });
    }

    const { key, dir } = catalogSort;
    rows.sort((a, b) => String(a[key] || '').localeCompare(String(b[key] || ''),
        undefined, { sensitivity: 'base' }) * dir);
    return rows;
}

function assignedIdSet() {
    const g = findGroup(activeGroupId);
    if (!g) return new Set();
    return catalogTab === 'views'
        ? new Set(g.dashboards.map((d) => d.id))
        : new Set(g.datasource_ids);
}

function renderCatalog() {
    const table = $('catalogTable');
    const rows = catalogRows();
    const columns = CATALOG_COLUMNS[catalogTab];
    const assigned = assignedIdSet();
    $('catalogCount').textContent = String(rows.length);

    // Drop selections that are no longer visible (filter/tab changed).
    const visibleIds = new Set(rows.map((r) => r.id));
    catalogSelected.forEach((id) => { if (!visibleIds.has(id)) catalogSelected.delete(id); });

    if (!rows.length) {
        const empty = (!(CATALOG.workbooks || []).length && !(CATALOG.datasources || []).length)
            ? 'Catalog is empty. Click <strong>Sync from Tableau</strong> above.'
            : `No ${catalogTab === 'views' ? 'views' : 'data sources'} match your filter.`;
        table.innerHTML = `<tbody><tr><td class="builder-empty" style="padding:22px;">${empty}</td></tr></tbody>`;
        updateBulkBar();
        return;
    }

    // Header — a "select all visible & unassigned" checkbox + sortable columns.
    const selectableCount = rows.filter((r) => !assigned.has(r.id)).length;
    const allSelected = selectableCount > 0 &&
        rows.every((r) => assigned.has(r.id) || catalogSelected.has(r.id));
    const caret = (k) => catalogSort.key === k
        ? `<span class="sort-caret">${catalogSort.dir > 0 ? '▲' : '▼'}</span>` : '';
    const head = `
        <thead><tr>
          <th class="col-check">
            <input type="checkbox" id="catalogSelectAll" ${allSelected ? 'checked' : ''}
                   ${selectableCount ? '' : 'disabled'} title="Select all shown">
          </th>
          ${columns.map((c) => `
            <th class="${c.sortable ? 'sortable' : ''}" data-sort="${c.key}">
              ${escHtml(c.label)}${c.sortable ? caret(c.key) : ''}
            </th>`).join('')}
          <th class="col-add"></th>
        </tr></thead>`;

    const body = rows.map((r) => {
        const already = assigned.has(r.id);
        const checked = catalogSelected.has(r.id);
        const cells = catalogTab === 'views'
            ? `<td><div class="ct-name"><span class="ci-icon"><i class="fa-solid fa-chart-column"></i></span>
                 <span class="ct-label" title="${escAttr(r.name)}">${escHtml(r.name)}</span></div></td>
               <td title="${escAttr(r.workbook)}">${escHtml(r.workbook) || '<span class="ct-muted">—</span>'}</td>
               <td title="${escAttr(r.project)}">${escHtml(r.project) || '<span class="ct-muted">—</span>'}</td>`
            : `<td><div class="ct-name"><span class="ci-icon"><i class="fa-solid fa-database"></i></span>
                 <span class="ct-label" title="${escAttr(r.name)}">${escHtml(r.name)}</span>
                 ${r.has_extracts ? '<span class="ct-type-pill extract">⚡ extract</span>' : ''}</div></td>
               <td>${r.type ? `<span class="ct-type-pill">${escHtml(r.type)}</span>` : '<span class="ct-muted">—</span>'}</td>
               <td title="${escAttr(r.project)}">${escHtml(r.project)}</td>`;
        return `
          <tr class="${already ? 'is-assigned' : ''}" data-id="${escAttr(r.id)}">
            <td class="col-check">
              <input type="checkbox" class="row-check" ${checked ? 'checked' : ''}
                     ${already ? 'disabled' : ''} title="${already ? 'Already in the active group' : 'Select'}">
            </td>
            ${cells}
            <td class="col-add">
              <button type="button" class="ci-add" data-role="add-row"
                      ${already ? 'disabled title="Already in the active group"' : 'title="Add to active group"'}>
                <i class="fa-solid ${already ? 'fa-check' : 'fa-plus'}"></i>
              </button>
            </td>
          </tr>`;
    }).join('');

    table.innerHTML = head + `<tbody>${body}</tbody>`;
    updateBulkBar();
}

function updateBulkBar() {
    const n = catalogSelected.size;
    $('catalogSelCount').textContent = String(n);
    const btn = $('catalogAddSelected');
    btn.disabled = n === 0 || !findGroup(activeGroupId);
}

// Sorting (header clicks).
$('catalogTable').addEventListener('click', (e) => {
    const th = e.target.closest('th.sortable');
    if (!th) return;
    const key = th.dataset.sort;
    if (catalogSort.key === key) catalogSort.dir *= -1;
    else catalogSort = { key, dir: 1 };
    renderCatalog();
});

// Checkbox + per-row add (delegated).
$('catalogTable').addEventListener('change', (e) => {
    if (e.target.id === 'catalogSelectAll') {
        const assigned = assignedIdSet();
        const rows = catalogRows();
        if (e.target.checked) rows.forEach((r) => { if (!assigned.has(r.id)) catalogSelected.add(r.id); });
        else rows.forEach((r) => catalogSelected.delete(r.id));
        renderCatalog();
        return;
    }
    if (e.target.classList.contains('row-check')) {
        const id = e.target.closest('tr').dataset.id;
        if (e.target.checked) catalogSelected.add(id);
        else catalogSelected.delete(id);
        updateBulkBar();
    }
});

$('catalogTable').addEventListener('click', (e) => {
    const addBtn = e.target.closest('[data-role="add-row"]');
    if (!addBtn) return;
    const id = addBtn.closest('tr').dataset.id;
    if (!requireActiveGroup()) return;
    addCatalogItem(id);
    renderGroups();
    renderCatalog();
    syncGroupsJson();
});

function requireActiveGroup() {
    if (findGroup(activeGroupId)) return true;
    const hint = $('catalogTargetHint');
    hint.textContent = 'Pick or create a group first.';
    hint.style.color = '#d83933';
    return false;
}

// Add one catalog row (by id) to the active group, respecting the active tab.
function addCatalogItem(id) {
    const g = findGroup(activeGroupId);
    if (!g) return;
    if (catalogTab === 'views') {
        if (g.dashboards.some((d) => d.id === id)) return;
        let found = null;
        (CATALOG.workbooks || []).some((wb) =>
            (wb.views || []).some((v) => { if (v.id === id) { found = v; return true; } return false; }));
        if (!found) return;
        g.dashboards.push({
            id: found.id,
            name: found.name || found.id,
            viz_url: found.viz_url || '',
            toolbar: 'hidden',
            icon: 'fa-chart-column',
            datasource_id: '',
        });
    } else {
        if (!g.datasource_ids.includes(id)) g.datasource_ids.push(id);
    }
}

function addSelectedToGroup() {
    if (!requireActiveGroup() || !catalogSelected.size) return;
    catalogSelected.forEach((id) => addCatalogItem(id));
    catalogSelected.clear();
    renderGroups();
    renderCatalog();
    syncGroupsJson();
}

// -----------------------------
// Advanced raw-JSON mirror
// -----------------------------
function syncGroupsJson() {
    // Serialize the builder's model back to the canonical stored shape.
    const serialized = GROUPS.map((g) => ({
        id: g.id,
        name: g.name,
        icon: g.icon,
        dashboards: g.dashboards.map((d) => ({
            id: d.id, name: d.name, viz_url: d.viz_url,
            toolbar: d.toolbar, icon: d.icon, datasource_id: d.datasource_id || '',
        })),
        datasource_ids: g.datasource_ids.slice(),
    }));
    $('groups_json').value = JSON.stringify(serialized, null, 2);
    $('groups_error').style.display = 'none';
}

// If the user edits the raw JSON, adopt it back into the model on blur.
$('groups_json').addEventListener('blur', () => {
    const raw = $('groups_json').value.trim();
    if (!raw) return;
    try {
        const parsed = JSON.parse(raw);
        if (!Array.isArray(parsed)) throw new Error('Groups must be a JSON array');
        GROUPS = parsed.map(normalizeGroup);
        if (!GROUPS.some((g) => g.id === activeGroupId)) activeGroupId = GROUPS[0]?.id || null;
        $('groups_error').style.display = 'none';
        renderGroups(); renderCatalog();
    } catch (err) {
        const el = $('groups_error');
        el.textContent = 'Invalid groups JSON: ' + err.message;
        el.style.display = 'block';
    }
});

// -----------------------------
// Save settings
// -----------------------------
async function saveSettings(event) {
    event.preventDefault();
    $('groups_error').style.display = 'none';

    // Prefer the builder model; validate the JSON mirror is coherent.
    let groups;
    try {
        const raw = $('groups_json').value.trim() || '[]';
        groups = JSON.parse(raw);
        if (!Array.isArray(groups)) throw new Error('Groups must be a JSON array');
    } catch (err) {
        const el = $('groups_error');
        el.textContent = 'Invalid groups JSON: ' + err.message;
        el.style.display = 'block';
        return;
    }

    const scopes = $('scopes').value.split(',').map((s) => s.trim()).filter(Boolean);

    const payload = {
        tableau: {
            server_url: $('server_url').value.trim(),
            site_content_url: $('site_content_url').value.trim(),
            site_name: $('site_name').value.trim(),
        },
        connected_app: {
            client_id: $('client_id').value.trim(),
            secret_id: $('secret_id').value.trim(),
            secret_value: $('secret_value').value,
        },
        jwt: {
            embedding_username: $('embedding_username').value.trim(),
            scopes: scopes.length ? scopes : ['tableau:views:embed', 'tableau:views:embed_authoring'],
            token_lifetime_seconds: Number($('token_lifetime_seconds').value) || 600,
        },
        portal: {
            groups,
            brand: { title: $('brand_title').value.trim() || 'Embedded Analytics Portal' },
            public_example: $('public_example').value || (EXAMPLES[0] && EXAMPLES[0].key) || 'grants',
            examples: EXAMPLES,
        },
    };

    try {
        const res = await fetch('/api/settings', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload),
        });
        if (!res.ok) {
            let detail = `HTTP ${res.status}`;
            try { const b = await res.json(); if (b.detail) detail = b.detail; } catch (_) {}
            throw new Error(detail);
        }
        showBanner('Settings saved.', true);
        $('secret_value').value = '';
        await loadSettings();
    } catch (err) {
        showBanner('Save failed: ' + err.message, false);
    }
}

// -----------------------------
// Test embed token minting
// -----------------------------
async function testToken() {
    const result = $('testResult');
    result.textContent = 'Minting…';
    result.className = 'settings-test-result';
    try {
        const res = await fetch('/api/embed-token');
        const body = await res.json();
        if (!res.ok) throw new Error(body.detail || `HTTP ${res.status}`);
        const secs = body.exp ? Math.max(0, body.exp - Math.floor(Date.now() / 1000)) : '?';
        result.textContent = `✓ Token minted (expires in ~${secs}s)`;
        result.classList.add('test-ok');
    } catch (err) {
        result.textContent = '✗ ' + err.message;
        result.classList.add('test-error');
    }
}

// -----------------------------
// Small escaping helpers
// -----------------------------
function escHtml(str) {
    const div = document.createElement('div');
    div.textContent = str == null ? '' : String(str);
    return div.innerHTML;
}
function escAttr(str) {
    return escHtml(str).replace(/"/g, '&quot;');
}

document.addEventListener('DOMContentLoaded', () => {
    loadSettings();
    $('settingsForm').addEventListener('submit', saveSettings);
    $('testBtn').addEventListener('click', testToken);
    $('syncBtn').addEventListener('click', syncFromTableau);
    $('server_url').addEventListener('input', updateEmbeddingPreview);

    // Example builder wiring.
    $('examplesList').addEventListener('input', onExamplesInput);
    $('examplesList').addEventListener('change', onExamplesInput);
    $('examplesList').addEventListener('click', onExamplesClick);
    $('addExampleBtn').addEventListener('click', addExample);
    $('newExampleName').addEventListener('keydown', (e) => {
        if (e.key === 'Enter') { e.preventDefault(); addExample(); }
    });
    $('examples_json').addEventListener('blur', parseExamplesJson);
});

// -----------------------------
// Lookups
// -----------------------------
function findGroup(id) { return GROUPS.find((g) => g.id === id) || null; }
function findDs(id) { return (CATALOG.datasources || []).find((d) => d.id === id) || null; }
