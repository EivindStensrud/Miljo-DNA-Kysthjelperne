/* panel.js - make the "Explore locations" panel easier to live with:
 *   - drag the right edge (or use the arrow keys on it) to make the panel narrower or wider; double-click resets.
 *     The width is remembered in this browser. A narrow panel leaves more of the map free to pan and zoom.
 *   - the location list can be hidden ("Hide list"), which happens by itself when the panel is narrow.
 *   - a "Draw area" button on the map (next to "Explore locations") starts the area tool of the Groups tab.
 * Loaded after script.js and groups.js.
 */
'use strict';

(function () {
    const KEY_W = 'kyst_panel_width', KEY_LIST = 'kyst_panel_list';
    const MIN_W = 340, NARROW = 640, STEP = 40;
    let listPref = 'auto';                              // auto | show | hide
    try { listPref = localStorage.getItem(KEY_LIST) || 'auto'; } catch (e) { /* storage blocked */ }

    function maxWidth() {
        const main = document.querySelector('main');
        return Math.max(MIN_W, (main ? main.clientWidth : window.innerWidth) - 60);
    }

    function listVisible(panel) {
        if (listPref === 'show') return true;
        if (listPref === 'hide') return false;
        return panel.offsetWidth >= NARROW;
    }

    function updateList() {
        const panel = document.getElementById('explorer'), col = document.getElementById('exploreListCol'),
            btn = document.getElementById('exploreListToggle');
        if (!panel || !col) return;
        const vis = listVisible(panel);
        col.classList.toggle('hidden', !vis);
        if (btn) {
            btn.textContent = vis ? t('Hide list') : t('Show list');
            btn.setAttribute('aria-pressed', vis ? 'true' : 'false');
        }
    }

    function setWidth(w, save) {
        const panel = document.getElementById('explorer'), handle = document.getElementById('explorerResize');
        if (!panel) return;
        const width = Math.round(Math.min(maxWidth(), Math.max(MIN_W, w)));
        panel.style.width = `${width}px`;
        if (handle) handle.setAttribute('aria-valuenow', String(width));
        if (save) { try { localStorage.setItem(KEY_W, String(width)); } catch (e) { /* ignore */ } }
        updateList();
    }

    function resetWidth() {
        const panel = document.getElementById('explorer');
        panel.style.width = '';
        try { localStorage.removeItem(KEY_W); } catch (e) { /* ignore */ }
        updateList();
    }

    function setup() {
        const panel = document.getElementById('explorer');
        if (!panel) return;

        // drag handle on the right edge of the panel
        const handle = document.createElement('div');
        handle.id = 'explorerResize';
        handle.tabIndex = 0;
        handle.setAttribute('role', 'separator');
        handle.setAttribute('aria-orientation', 'vertical');
        handle.setAttribute('aria-valuemin', String(MIN_W));
        handle.setAttribute('aria-label', t('Panel width: drag, or use the arrow keys. Double-click resets.'));
        handle.title = t('Drag to make the panel narrower or wider (double-click resets)');
        handle.className = 'absolute top-0 bottom-0 -right-2 w-4 z-10 cursor-col-resize flex items-center justify-center group focus:outline-none';
        handle.innerHTML = '<span class="block h-16 w-1.5 rounded-full bg-slate-500 group-hover:bg-primary group-focus:bg-primary transition-colors"></span>';
        panel.appendChild(handle);

        let dragging = false;
        handle.addEventListener('pointerdown', ev => {
            dragging = true;
            handle.setPointerCapture(ev.pointerId);
            document.body.style.userSelect = 'none';
            ev.preventDefault();
        });
        handle.addEventListener('pointermove', ev => {
            if (!dragging) return;
            setWidth(ev.clientX - panel.getBoundingClientRect().left, false);
        });
        const stop = ev => {
            if (!dragging) return;
            dragging = false;
            document.body.style.userSelect = '';
            try { handle.releasePointerCapture(ev.pointerId); } catch (e) { /* ignore */ }
            setWidth(panel.offsetWidth, true);
        };
        handle.addEventListener('pointerup', stop);
        handle.addEventListener('pointercancel', stop);
        handle.addEventListener('dblclick', resetWidth);
        handle.addEventListener('keydown', ev => {
            if (ev.key === 'ArrowLeft') { setWidth(panel.offsetWidth - STEP, true); ev.preventDefault(); }
            else if (ev.key === 'ArrowRight') { setWidth(panel.offsetWidth + STEP, true); ev.preventDefault(); }
            else if (ev.key === 'Home') { setWidth(MIN_W, true); ev.preventDefault(); }
            else if (ev.key === 'Enter') { resetWidth(); ev.preventDefault(); }
        });

        // show / hide the location list
        const btn = document.getElementById('exploreListToggle');
        if (btn) btn.addEventListener('click', () => {
            listPref = listVisible(panel) ? 'hide' : 'show';
            try { localStorage.setItem(KEY_LIST, listPref); } catch (e) { /* ignore */ }
            updateList();
        });

        let saved = 0;
        try { saved = parseInt(localStorage.getItem(KEY_W) || '0', 10); } catch (e) { /* ignore */ }
        if (saved) setWidth(saved, false);
        new MutationObserver(updateList).observe(panel, { attributes: true, attributeFilter: ['class'] });   // panel opened
        window.addEventListener('resize', () => { if (panel.style.width) setWidth(panel.offsetWidth, false); else updateList(); });
        updateList();

        // "Draw area" button on the map
        const draw = document.getElementById('drawAreaBtn');
        if (draw) draw.addEventListener('click', () => {
            if (typeof startDraw !== 'function') return;
            if (!exploreOpen) { openExplorer('groups'); }
            exploreTab = 'groups';
            if (!locGroups.length) newGroup();
            startDraw();
        });
    }

    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', setup);
    else setup();
})();
