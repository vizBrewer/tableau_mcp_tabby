// =============================================================================
//  Generic example page — renders any public-facing example from its config
//  (/api/example/{key}): theme, header, VDS-driven stat cards, filters, and the
//  embedded Tableau viz. Replaces the old bespoke grants.js / usda_hemp.js.
// =============================================================================

const statusEl = document.getElementById('viz-status');
let viz = null;
let FilterUpdateTypeRef = null;
let CONFIG = null;

function escHtml(str) {
    const d = document.createElement('div');
    d.textContent = str == null ? '' : String(str);
    return d.innerHTML;
}

// Which example: ?key= wins; otherwise ask the server for the default.
async function resolveKey() {
    const q = new URLSearchParams(location.search).get('key');
    if (q) return q;
    try {
        const res = await fetch('/api/examples');
        if (res.ok) return (await res.json()).selected;
    } catch (_) { /* fall through */ }
    return 'grants';
}

function applyTheme(theme) {
    if (!theme) return;
    const root = document.documentElement.style;
    if (theme.primary) root.setProperty('--primary', theme.primary);
    if (theme.accent) root.setProperty('--accent', theme.accent);
}

function renderChrome(cfg) {
    document.title = cfg.title || cfg.label || 'Example Dashboard';
    document.getElementById('pageTitle').innerHTML =
        (cfg.icon ? `<i class="fa-solid ${escHtml(cfg.icon)}"></i> ` : '') + escHtml(cfg.title || cfg.label || '');
    document.getElementById('pageSubtitle').textContent = cfg.subtitle || '';
    document.getElementById('embedTitle').textContent = (cfg.label || 'Interactive') + ' — Interactive Dashboard';
    if (cfg.footer) document.getElementById('pageFooter').textContent = cfg.footer;
}

// Stat cards: render placeholders immediately, then fill from the stats API.
function renderStatSkeleton(cfg) {
    const host = document.getElementById('stats');
    host.innerHTML = (cfg.stats || []).map((s) =>
        `<div class="stat-card"><div class="val">—</div><div class="lbl">${escHtml(s.label || '')}</div></div>`
    ).join('');
}

async function loadStats(key) {
    const cards = document.querySelectorAll('#stats .stat-card .val');
    try {
        const res = await fetch(`/api/example/${encodeURIComponent(key)}/stats`);
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const { stats } = await res.json();
        (stats || []).forEach((s, i) => { if (cards[i]) cards[i].textContent = s.value; });
    } catch (err) {
        console.warn('Could not load stats:', err);
        cards.forEach((c) => { c.textContent = 'n/a'; });
    }
}

function renderFilters(cfg) {
    const host = document.getElementById('filters');
    const filters = cfg.filters || [];
    if (!filters.length) { host.innerHTML = ''; return; }
    // An "All" (empty value) option is always prepended; config options carry
    // only the concrete values.
    const optionHtml = (o) => {
        const value = typeof o === 'string' ? o : o.value;
        if (value === '') return '';
        const label = typeof o === 'string' ? o : (o.label || o.value);
        return `<option value="${escHtml(value)}">${escHtml(label)}</option>`;
    };
    host.innerHTML = '<label>Filter:</label>' + filters.map((f) =>
        `<select data-field="${escHtml(f.field || '')}" id="flt-${escHtml(f.id || f.field)}">
            <option value="">${escHtml(f.label || 'All')}: All</option>
            ${(f.options || []).map(optionHtml).join('')}
         </select>`
    ).join('') + '<button class="filter-apply" id="applyBtn">Apply</button>';
    document.getElementById('applyBtn').addEventListener('click', applyFilters);
}

async function embedViz(cfg) {
    const wrapper = document.getElementById('vizWrapper');
    const vzc = cfg.viz || {};
    if (!cfg.viz_url) {
        statusEl.textContent = 'No viz configured';
        wrapper.innerHTML = '<div style="padding:40px;color:#6b7280;">No viz URL set for this example.</div>';
        return;
    }
    try {
        const pc = await getPortalConfig();
        await loadEmbeddingApi(pc.embedding_api_url);
        try {
            const mod = await import(pc.embedding_api_url);
            FilterUpdateTypeRef = mod.FilterUpdateType || null;
        } catch (_) { /* string-literal fallback below */ }

        const { token } = await getEmbedToken();
        viz = document.createElement('tableau-viz');
        viz.setAttribute('src', cfg.viz_url);
        viz.setAttribute('token', token);
        viz.setAttribute('toolbar', vzc.toolbar || 'bottom');
        if (vzc.hide_tabs) viz.setAttribute('hide-tabs', '');

        const h = Number(vzc.height) || 700;
        viz.style.height = h + 'px';
        wrapper.style.minHeight = h + 'px';
        if (vzc.width && vzc.width !== 'full') {
            viz.style.width = Number(vzc.width) + 'px';
        } else {
            viz.style.width = '100%';
            viz.style.minWidth = '1200px';
        }

        viz.addEventListener('firstinteractive', () => {
            statusEl.textContent = 'Loaded';
            statusEl.style.color = 'rgba(255,255,255,0.9)';
        });

        wrapper.innerHTML = '';
        wrapper.appendChild(viz);
    } catch (err) {
        statusEl.textContent = 'Error: ' + err.message;
        statusEl.style.color = '#ffd2d2';
    }
}

async function applyFilters() {
    if (!viz || !viz.workbook) return;
    const replace = (FilterUpdateTypeRef && FilterUpdateTypeRef.Replace) || 'replace';
    const all = (FilterUpdateTypeRef && FilterUpdateTypeRef.All) || 'all';
    try {
        const sheet = viz.workbook.activeSheet;
        for (const sel of document.querySelectorAll('#filters select')) {
            const field = sel.dataset.field;
            const val = sel.value;
            if (!field) continue;
            await sheet.applyFilterAsync(field, val ? [val] : [], val ? replace : all);
        }
    } catch (err) {
        console.warn('Filter error — check field names match your workbook:', err);
    }
}

(async function init() {
    const key = await resolveKey();
    try {
        const res = await fetch(`/api/example/${encodeURIComponent(key)}`);
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        CONFIG = await res.json();
    } catch (err) {
        document.getElementById('pageTitle').textContent = 'Example not found';
        statusEl.textContent = err.message;
        return;
    }
    applyTheme(CONFIG.theme);
    renderChrome(CONFIG);
    renderStatSkeleton(CONFIG);
    renderFilters(CONFIG);
    embedViz(CONFIG);
    loadStats(key);
})();
