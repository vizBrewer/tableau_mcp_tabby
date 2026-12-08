// =============================================================================
//  Shared nav helper: point the "example" nav link at the currently-selected
//  public-facing example page and label it accordingly.
//
//  Any anchor with [data-example-link] gets its href set to /example and its
//  text/icon updated to the selected page (from /api/examples). Loaded on every
//  page that shows the top nav.
// =============================================================================
(async function updateExampleNav() {
    const links = document.querySelectorAll('[data-example-link]');
    if (!links.length) return;
    try {
        const res = await fetch('/api/examples');
        if (!res.ok) return;
        const { examples, selected } = await res.json();
        const active = (examples || []).find((e) => e.key === selected) || (examples || [])[0];
        if (!active) return;
        links.forEach((a) => {
            a.setAttribute('href', '/example');
            const icon = a.querySelector('i');
            if (icon && active.icon) icon.className = `fa-solid ${active.icon}`;
            const label = a.querySelector('[data-example-label]');
            if (label) label.textContent = active.label;
        });
    } catch (_) { /* non-fatal: leave the static fallback link as-is */ }
})();
