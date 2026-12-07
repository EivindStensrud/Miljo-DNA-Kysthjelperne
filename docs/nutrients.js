/* nutrients.js - status classes for Total N and Total P, and the "Nutrients" tab (compare years, months, areas).
 * Loaded after script.js and groups.js (shares their variables). Everything is calculated in the browser.
 *
 * LIMITS: Norwegian classification of coastal water (Veileder 02:2018, report M-2529; the "traffic light" table for the
 * Inner and Outer Oslofjord), surface water with salinity 18 or more. Summer limits = June-August, winter limits =
 * December-February. The months in between have no official limits; BETWEEN_SEASONS decides what is used for them.
 * The official method classifies a seasonal AVERAGE of a water body. Here every single sample is classified, so the
 * result is an indication, not an official status.
 */
'use strict';

// months between the seasons:  'interpolate' = gradual shift between winter and summer limits (Mar 25 %, Apr 50 %, May 75 %
// of the way to summer; Sep 75 %, Oct 50 %, Nov 25 %),  'average' = the plain average of winter and summer limits for all
// six months,  'none' = samples from these months are not classified
const BETWEEN_SEASONS = 'interpolate';

// limits between the classes in µg/L: very good | good | moderate | poor | very poor
const NUTRIENT_LIMITS = {
    tn:   { label: 'Total N', toUg: 1000, summer: [250, 330, 500, 800], winter: [291, 380, 560, 800] },   // tn is stored in mg/L
    totp: { label: 'Total P', toUg: 1,    summer: [11.5, 16, 29, 60],   winter: [20, 25, 42, 60] }
};
const NUT_CLASS_NAMES = ['Very good', 'Good', 'Moderate', 'Poor', 'Very poor'];
const NUT_CLASS_COLORS = ['#4A90D9', '#2EC483', '#F5D547', '#FEA11B', '#E5484D'];      // blue, green, yellow, orange, red
const NUT_NONE_COLOR = '#B2B3B7';
const NUT_LOW_SALINITY = 18;                           // the limits are made for salinity 18 or more
const INTERPOLATED = { 3: 0.25, 4: 0.5, 5: 0.75, 9: 0.75, 10: 0.5, 11: 0.25 };
const MONTH_LABELS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

let nutParam = 'tn';                                   // 'tn' | 'totp'
let nutBy = 'year';                                    // rows of the status list: year | season | month | area | group
let nutCols = 'year';                                  // columns of the area table: year | season | month

// ---- classification ---------------------------------------------------------------------------------------------
const seasonOfMonth = m => (m >= 6 && m <= 8 ? 'summer' : (m === 12 || m <= 2 ? 'winter' : 'between'));

// share of the summer limits used in a month (1 = summer limits, 0 = winter limits, null = not classified)
function summerShare(month) {
    const season = seasonOfMonth(month);
    if (season === 'summer') return 1;
    if (season === 'winter') return 0;
    if (BETWEEN_SEASONS === 'none') return null;
    return BETWEEN_SEASONS === 'average' ? 0.5 : INTERPOLATED[month];
}

function nutrientLimits(key, month) {
    const w = summerShare(month), L = NUTRIENT_LIMITS[key];
    if (w === null || w === undefined || !L) return null;
    return L.summer.map((s, i) => Math.round((w * s + (1 - w) * L.winter[i]) * 100) / 100);
}

// the table reads "<250", "250-330", ... ">800": a value on a limit goes to the poorer class, except the last limit
function classOfValue(value, limits) {
    let c = 0;
    for (let i = 0; i < limits.length; i++) if (i === limits.length - 1 ? value > limits[i] : value >= limits[i]) c = i + 1;
    return c;
}

const monthOfDate = d => { const m = /^\d{4}-(\d{2})/.exec(d || ''); const n = m ? +m[1] : 0; return n >= 1 && n <= 12 ? n : null; };

// Class of one sample: { cls 0-4, value (µg/L), month, season, limits, censored } or { cls: null, why }
function nutrientClass(s, key) {
    if (!s._nc) s._nc = {};
    if (s._nc[key] !== undefined) return s._nc[key];
    const L = NUTRIENT_LIMITS[key];
    let out;
    const raw = s[key], loq = key === 'totp' && raw === null ? parseFloat((s.totpFlag || '').replace('<', '')) : NaN;
    if (raw === null && !Number.isFinite(loq)) out = { cls: null, why: 'no value' };
    else if (raw !== null && s.qc.has(key)) out = { cls: null, why: 'flagged' };
    else {
        const month = monthOfDate(s.date);
        const limits = month ? nutrientLimits(key, month) : null;
        if (!month) out = { cls: null, why: 'no date' };
        else if (!limits) out = { cls: null, why: 'between seasons' };
        else if (raw === null) {                           // below the detection limit: certain only if that limit is in the best class
            out = loq <= limits[0] ? { cls: 0, value: loq / 2, censored: true, month, season: seasonOfMonth(month), limits } : { cls: null, why: 'no value' };
        } else {
            const value = raw * L.toUg;
            out = { cls: classOfValue(value, limits), value, censored: false, month, season: seasonOfMonth(month), limits };
        }
    }
    s._nc[key] = out;
    return out;
}

const nutClassName = c => (c === null || c === undefined ? 'Not classified' : NUT_CLASS_NAMES[c]);
const nutClassColor = c => (c === null || c === undefined ? NUT_NONE_COLOR : NUT_CLASS_COLORS[c]);
const nutBasis = c => (c.season === 'between' ? 'between seasons (indicative)' : `${c.season} limits`);
const fmtUg = v => (v >= 100 ? v.toFixed(0) : v >= 10 ? v.toFixed(1) : (+v.toPrecision(2)).toString());

// "typical" class of several samples: the middle one (the poorer of the two middle ones when the number is even)
function typicalClass(classes) {
    if (!classes.length) return null;
    const a = [...classes].sort((x, y) => x - y);
    return a[Math.floor(a.length / 2)];
}

function classCounts(items) {
    const n = [0, 0, 0, 0, 0];
    items.forEach(x => { n[x.c.cls]++; });
    return n;
}

// ---- hooks used by script.js / groups.js --------------------------------------------------------------------------------
function nutrientFill(s, key) { return nutClassColor(nutrientClass(s, key).cls); }

function nutrientLegendItems() {
    return NUT_CLASS_NAMES.map((n, i) => [NUT_CLASS_COLORS[i], n]).concat([[NUT_NONE_COLOR, 'Not classified']]);
}

function nutrientTooltipLine(s) {
    return ['tn', 'totp'].map(k => { const c = nutrientClass(s, k); return c.cls === null ? null : `${NUTRIENT_LIMITS[k].label}: ${NUT_CLASS_NAMES[c.cls]}`; }).filter(Boolean).join(' · ');
}

// one sample: class under the value of a statistics card
function nutrientCard(card, s, key) {
    const c = nutrientClass(s, key);
    if (c.cls === null) return card;
    card.style.borderLeft = `4px solid ${nutClassColor(c.cls)}`;
    const d = h('div', 'text-[11px] font-semibold leading-snug mt-0.5', `${NUT_CLASS_NAMES[c.cls]} · ${nutBasis(c)}`);
    d.style.color = nutClassColor(c.cls);
    card.appendChild(d);
    return card;
}

// several samples: small bar with the classes of the samples
function nutrientUnitCard(card, samples, key) {
    const items = classified(samples, key);
    if (!items.length) return card;
    card.appendChild(classBar(classCounts(items), 6));
    card.appendChild(h('div', 'text-[10px] text-slate-500 mt-0.5', `${items.length} classified`));
    return card;
}

function nutrientStatCards(filtered) {
    return ['tn', 'totp'].map(key => {
        const items = classified(filtered, key);
        const typ = typicalClass(items.map(x => x.c.cls));
        const card = statCard(`${NUTRIENT_LIMITS[key].label} status`, items.length ? NUT_CLASS_NAMES[typ] : '–', items.length ? `typical class · ${items.length} classified` : 'no samples can be classified');
        if (items.length) { card.appendChild(classBar(classCounts(items), 6)); card.style.borderLeft = `4px solid ${nutClassColor(typ)}`; }
        return card;
    });
}

// columns for the nutrient download of the groups (groups.js)
const NUTRIENT_CSV_HEADER = ['total_n_class', 'total_p_class', 'class_limits_used'];
function nutrientCsvCells(s) {
    const a = nutrientClass(s, 'tn'), b = nutrientClass(s, 'totp'), any = a.cls !== null ? a : (b.cls !== null ? b : null);
    return [a.cls === null ? '' : NUT_CLASS_NAMES[a.cls], b.cls === null ? '' : NUT_CLASS_NAMES[b.cls], any ? (any.season === 'between' ? `between seasons (${BETWEEN_SEASONS})` : any.season) : ''];
}

const star = () => { const s = h('span', '', ' *'); s.setAttribute('data-no-i18n', ''); return s; };

// ---- pieces of the tab ------------------------------------------------------------------------------------------------
const classified = (samples, key) => samples.map(s => ({ s, c: nutrientClass(s, key) })).filter(x => x.c.cls !== null);

function classBar(counts, height) {
    const total = counts.reduce((a, b) => a + b, 0);
    const bar = h('div');
    bar.style.cssText = `display:flex;height:${height}px;border-radius:3px;overflow:hidden;background:#334155;margin-top:4px;min-width:60px`;
    counts.forEach((n, i) => {
        if (!n) return;
        const seg = h('div');
        seg.style.cssText = `width:${100 * n / total}%;background:${NUT_CLASS_COLORS[i]}`;
        seg.title = `${t(NUT_CLASS_NAMES[i])}: ${n}`;
        bar.appendChild(seg);
    });
    bar.setAttribute('role', 'img');
    bar.setAttribute('aria-label', counts.map((n, i) => `${t(NUT_CLASS_NAMES[i])}: ${n}`).join(', '));
    bar.setAttribute('data-no-i18n', '');
    return bar;
}

// season of a date, with the year it belongs to (December counts with the following January and February)
function seasonKey(date) {
    const y = +date.slice(0, 4), m = monthOfDate(date);
    if (m === 12) return { sort: `${y}-12`, label: `Winter ${y}/${String(y + 1).slice(2)}`, between: false };
    if (m <= 2) return { sort: `${y - 1}-12`, label: `Winter ${y - 1}/${String(y).slice(2)}`, between: false };
    if (m <= 5) return { sort: `${y}-03`, label: `Spring ${y}`, between: true };
    if (m <= 8) return { sort: `${y}-06`, label: `Summer ${y}`, between: false };
    return { sort: `${y}-09`, label: `Autumn ${y}`, between: true };
}

function nutKey(x, by) {                                // -> { sort, label, between }
    const s = x.s;
    if (by === 'year') return { sort: s.date.slice(0, 4), label: s.date.slice(0, 4) };
    if (by === 'month') return { sort: s.date.slice(0, 7), label: s.date.slice(0, 7), between: x.c.season === 'between' };
    if (by === 'season') return seasonKey(s.date);
    if (by === 'group') { const g = hasPos(s) ? groupOfPos(posKey(s)) : null; return g ? { sort: g.id, label: gName(g) } : null; }
    return { sort: (s.area || '~').toLowerCase(), label: s.area || 'Unknown area' };
}

function nutGroups(items, by) {
    const m = new Map();
    items.forEach(x => {
        const k = nutKey(x, by);
        if (!k) return;
        if (!m.has(k.sort)) m.set(k.sort, { ...k, items: [] });
        m.get(k.sort).items.push(x);
    });
    return [...m.values()].sort((a, b) => a.sort.localeCompare(b.sort, 'nb'));
}

function nutSummary(items) {
    const counts = classCounts(items), vals = items.map(x => x.c.value);
    // more than half below the detection limit: the median is only known as "< limit"
    const cens = items.filter(x => x.c.censored);
    const medText = cens.length * 2 > items.length ? `<${cens[0].c.value * 2}` : fmtUg(median(vals));
    return { n: items.length, counts, med: median(vals), medText, typ: typicalClass(items.map(x => x.c.cls)), good: (counts[0] + counts[1]) / items.length };
}

const nutToggle = (options, current, onPick) => {
    const wrap = h('div', 'inline-flex rounded-md overflow-hidden border border-slate-600');
    options.forEach(([val, label]) => {
        const b = h('button', 'text-xs font-semibold px-2.5 py-1 ' + (val === current ? 'bg-primary text-black' : 'bg-slate-800 text-slate-200 hover:bg-slate-700'), label);
        b.type = 'button';
        b.setAttribute('aria-pressed', val === current ? 'true' : 'false');
        b.addEventListener('click', () => onPick(val));
        wrap.appendChild(b);
    });
    return wrap;
};

function limitsTable(key) {
    const L = NUTRIENT_LIMITS[key];
    const tb = h('table', 'text-[11px] mt-2');
    tb.style.borderCollapse = 'separate'; tb.style.borderSpacing = '2px';
    const hd = h('tr');
    hd.appendChild(h('th', 'text-left text-slate-400 font-medium pr-2', 'Limits (µg/L)'));
    NUT_CLASS_NAMES.forEach((n, i) => { const th = h('th', 'px-2 py-0.5 font-semibold text-black rounded', n); th.style.background = NUT_CLASS_COLORS[i]; hd.appendChild(th); });
    tb.appendChild(hd);
    const row = (label, lim) => {
        const tr = h('tr');
        tr.appendChild(h('td', 'text-slate-300 pr-2 whitespace-nowrap', label));
        [`< ${lim[0]}`, `${lim[0]}–${lim[1]}`, `${lim[1]}–${lim[2]}`, `${lim[2]}–${lim[3]}`, `> ${lim[3]}`].forEach(x => { const td = h('td', 'px-2 py-0.5 text-center text-slate-200 bg-slate-800 rounded', x); td.setAttribute('data-no-i18n', ''); tr.appendChild(td); });
        tb.appendChild(tr);
    };
    row('Summer (June–August)', L.summer);
    row('Winter (December–February)', L.winter);
    return tb;
}

// value through the year: every sample at its day of the year, on top of the class limits of each month
function seasonChart(items, key) {
    const NS = 'http://www.w3.org/2000/svg';
    const el = (tag, attrs, text) => { const e = document.createElementNS(NS, tag); Object.entries(attrs || {}).forEach(([k, v]) => e.setAttribute(k, v)); if (text !== undefined) e.textContent = text; return e; };
    const W = 720, H = 300, M = { l: 52, r: 10, t: 10, b: 30 };
    const L = NUTRIENT_LIMITS[key];
    const vals = items.map(x => Math.max(x.c.value, 0.1));
    const lo = Math.pow(10, Math.floor(Math.log10(Math.min(...vals, L.summer[0] * 0.5)))), hi = Math.pow(10, Math.ceil(Math.log10(Math.max(...vals, L.winter[3] * 1.5))));
    const x = f => M.l + (W - M.l - M.r) * f / 12;      // f: 0 = 1 January, 12 = 31 December
    const y = v => M.t + (H - M.t - M.b) * (1 - (Math.log10(Math.min(Math.max(v, lo), hi)) - Math.log10(lo)) / (Math.log10(hi) - Math.log10(lo)));
    const svg = el('svg', { viewBox: `0 0 ${W} ${H}`, width: '100%', role: 'img', 'aria-label': 'Values through the year on top of the class limits' });
    svg.style.cssText = 'display:block;background:#1e293b;border:1px solid #334155;border-radius:8px';
    for (let m = 1; m <= 12; m++) {                    // class bands, month by month
        const lim = nutrientLimits(key, m);
        const edges = lim ? [lo, ...lim, hi] : [lo, hi];
        for (let i = 0; i < edges.length - 1; i++) {
            const top = Math.min(edges[i + 1], hi), bottom = Math.max(edges[i], lo);
            if (top <= bottom) continue;
            svg.appendChild(el('rect', { x: x(m - 1), y: y(top), width: x(m) - x(m - 1), height: y(bottom) - y(top), fill: lim ? NUT_CLASS_COLORS[i] : '#475569', 'fill-opacity': seasonOfMonth(m) === 'between' ? 0.2 : 0.34 }));
        }
        svg.appendChild(el('text', { x: (x(m - 1) + x(m)) / 2, y: H - 10, 'text-anchor': 'middle', 'font-size': 11, fill: '#cbd5e1' }, MONTH_LABELS[m - 1]));
    }
    for (let p = Math.log10(lo); p <= Math.log10(hi) + 1e-9; p++) {    // y axis: one line per power of ten, light lines at 2 and 5
        [1, 2, 5].forEach(k => {
            const v = k * Math.pow(10, p);
            if (v > hi * 1.0001) return;
            svg.appendChild(el('line', { x1: M.l, x2: W - M.r, y1: y(v), y2: y(v), stroke: '#0f172a', 'stroke-opacity': k === 1 ? 0.55 : 0.2, 'stroke-width': 1 }));
            if (k === 1) { const tx = el('text', { x: M.l - 6, y: y(v) + 4, 'text-anchor': 'end', 'font-size': 11, fill: '#cbd5e1' }, String(+v.toPrecision(1))); tx.setAttribute('data-no-i18n', ''); svg.appendChild(tx); }
        });
    }
    const yl = el('text', { x: 12, y: (M.t + H - M.b) / 2, 'text-anchor': 'middle', 'font-size': 11, fill: '#94a3b8', transform: `rotate(-90 12 ${(M.t + H - M.b) / 2})` }, 'µg/L (logarithmic)');
    svg.appendChild(yl);
    const years = [...new Set(items.map(i => i.s.date.slice(0, 4)))].sort();
    const colorOf = yr => CAMPAIGN_PALETTE[years.indexOf(yr) % CAMPAIGN_PALETTE.length];
    items.forEach(it => {
        const d = it.s.date, m = it.c.month, day = +d.slice(8, 10) || 15, dim = new Date(+d.slice(0, 4), m, 0).getDate();
        const c = el('circle', { cx: x(m - 1 + (day - 0.5) / dim), cy: y(Math.max(it.c.value, 0.1)), r: 4, fill: colorOf(d.slice(0, 4)), stroke: '#0f172a', 'stroke-width': 1, tabindex: 0 });
        c.style.cursor = 'pointer';
        const tt = el('title', {}, `${t('Sample')} ${it.s.id}${it.s.area ? ' · ' + it.s.area : ''} · ${d} · ${it.c.censored ? '<' + it.c.value * 2 : fmtUg(it.c.value)} µg/L · ${t(NUT_CLASS_NAMES[it.c.cls])}`);
        tt.setAttribute('data-no-i18n', '');
        c.appendChild(tt);
        c.addEventListener('click', ev => onEdnaMarkerClick(it.s, ev));
        svg.appendChild(c);
    });
    const wrap = h('div', 'mt-2');
    wrap.appendChild(svg);
    const leg = h('div', 'flex flex-wrap gap-x-3 gap-y-1 text-[11px] text-slate-300 mt-1');
    years.forEach(yr => { const w = h('span', 'inline-flex items-center gap-1'); const dot = h('span', 'inline-block w-2.5 h-2.5 rounded-full'); dot.style.background = colorOf(yr); const tx = h('span', '', yr); w.append(dot, tx); w.setAttribute('data-no-i18n', ''); leg.appendChild(w); });
    wrap.appendChild(leg);
    return wrap;
}

// value over time: every sample at its date on top of the class limits of each month, with the median of each month as a
// trend line (a median is not pulled away by a few odd samples)
const TREND_MIN_SAMPLES = 3;
function timeChart(items, key) {
    const NS = 'http://www.w3.org/2000/svg';
    const el = (tag, attrs, text) => { const e = document.createElementNS(NS, tag); Object.entries(attrs || {}).forEach(([k, v]) => e.setAttribute(k, v)); if (text !== undefined) e.textContent = text; return e; };
    const W = 720, H = 300, M = { l: 52, r: 10, t: 10, b: 30 };
    const L = NUTRIENT_LIMITS[key];
    const vals = items.map(x => Math.max(x.c.value, 0.1));
    const lo = Math.pow(10, Math.floor(Math.log10(Math.min(...vals, L.summer[0] * 0.5)))), hi = Math.pow(10, Math.ceil(Math.log10(Math.max(...vals, L.winter[3] * 1.5))));
    const mi = d => (+d.slice(0, 4)) * 12 + (+d.slice(5, 7)) - 1;          // month number
    const dates = items.map(i => i.s.date).sort();
    const m0 = mi(dates[0]), m1 = mi(dates[dates.length - 1]) + 1, span = Math.max(m1 - m0, 1);
    const x = f => M.l + (W - M.l - M.r) * (f - m0) / span;
    const y = v => M.t + (H - M.t - M.b) * (1 - (Math.log10(Math.min(Math.max(v, lo), hi)) - Math.log10(lo)) / (Math.log10(hi) - Math.log10(lo)));
    const frac = d => { const dim = new Date(+d.slice(0, 4), +d.slice(5, 7), 0).getDate(); return mi(d) + ((+d.slice(8, 10) || 15) - 0.5) / dim; };
    const svg = el('svg', { viewBox: `0 0 ${W} ${H}`, width: '100%', role: 'img', 'aria-label': 'Values over time on top of the class limits' });
    svg.style.cssText = 'display:block;background:#1e293b;border:1px solid #334155;border-radius:8px';
    for (let m = m0; m < m1; m++) {
        const month = (m % 12) + 1, lim = nutrientLimits(key, month);
        const edges = lim ? [lo, ...lim, hi] : [lo, hi];
        for (let i = 0; i < edges.length - 1; i++) {
            const top = Math.min(edges[i + 1], hi), bottom = Math.max(edges[i], lo);
            if (top <= bottom) continue;
            svg.appendChild(el('rect', { x: x(m), y: y(top), width: x(m + 1) - x(m) + 0.5, height: y(bottom) - y(top), fill: lim ? NUT_CLASS_COLORS[i] : '#475569', 'fill-opacity': seasonOfMonth(month) === 'between' ? 0.2 : 0.34 }));
        }
        if (month === 1 || m === m0) {                  // year labels
            if (month === 1) svg.appendChild(el('line', { x1: x(m), x2: x(m), y1: M.t, y2: H - M.b + 4, stroke: '#0f172a', 'stroke-opacity': 0.6 }));
            const tx = el('text', { x: x(m) + 3, y: H - 10, 'font-size': 11, fill: '#cbd5e1' }, String(Math.floor(m / 12)));
            tx.setAttribute('data-no-i18n', '');
            if (month === 1 || mi(`${Math.floor(m / 12) + 1}-01`) - m > 3) svg.appendChild(tx);
        } else if (span <= 30 && (month === 4 || month === 7 || month === 10)) {
            svg.appendChild(el('text', { x: x(m) + 3, y: H - 10, 'font-size': 10, fill: '#94a3b8' }, MONTH_LABELS[month - 1]));
        }
    }
    for (let p = Math.log10(lo); p <= Math.log10(hi) + 1e-9; p++) {
        [1, 2, 5].forEach(k => {
            const v = k * Math.pow(10, p);
            if (v > hi * 1.0001) return;
            svg.appendChild(el('line', { x1: M.l, x2: W - M.r, y1: y(v), y2: y(v), stroke: '#0f172a', 'stroke-opacity': k === 1 ? 0.55 : 0.2, 'stroke-width': 1 }));
            if (k === 1) { const tx = el('text', { x: M.l - 6, y: y(v) + 4, 'text-anchor': 'end', 'font-size': 11, fill: '#cbd5e1' }, String(+v.toPrecision(1))); tx.setAttribute('data-no-i18n', ''); svg.appendChild(tx); }
        });
    }
    svg.appendChild(el('text', { x: 12, y: (M.t + H - M.b) / 2, 'text-anchor': 'middle', 'font-size': 11, fill: '#94a3b8', transform: `rotate(-90 12 ${(M.t + H - M.b) / 2})` }, 'µg/L (logarithmic)'));
    items.forEach(it => {
        const c = el('circle', { cx: x(frac(it.s.date)), cy: y(Math.max(it.c.value, 0.1)), r: 3.2, fill: '#e2e8f0', 'fill-opacity': 0.75, stroke: '#0f172a', 'stroke-width': 0.8 });
        c.style.cursor = 'pointer';
        const tt = el('title', {}, `${t('Sample')} ${it.s.id}${it.s.area ? ' · ' + it.s.area : ''} · ${it.s.date} · ${it.c.censored ? '<' + it.c.value * 2 : fmtUg(it.c.value)} µg/L · ${t(NUT_CLASS_NAMES[it.c.cls])}`);
        tt.setAttribute('data-no-i18n', '');
        c.appendChild(tt);
        c.addEventListener('click', ev => onEdnaMarkerClick(it.s, ev));
        svg.appendChild(c);
    });
    // trend: median of each month with enough samples; the line is broken where months are missing
    const byMonth = new Map();
    items.forEach(it => { const k = mi(it.s.date); if (!byMonth.has(k)) byMonth.set(k, []); byMonth.get(k).push(it.c.value); });
    const med = [...byMonth.entries()].filter(([, v]) => v.length >= TREND_MIN_SAMPLES).map(([k, v]) => ({ k, v: median(v), n: v.length })).sort((a, b) => a.k - b.k);
    let seg = [];
    const flush = () => { if (seg.length > 1) svg.appendChild(el('polyline', { points: seg.map(p => `${x(p.k + 0.5).toFixed(1)},${y(Math.max(p.v, 0.1)).toFixed(1)}`).join(' '), fill: 'none', stroke: '#ffffff', 'stroke-width': 2.5, 'stroke-linejoin': 'round' })); seg = []; };
    med.forEach((p, i) => { if (i && p.k - med[i - 1].k > 2) flush(); seg.push(p); });
    flush();
    med.forEach(p => {
        const d = el('circle', { cx: x(p.k + 0.5), cy: y(Math.max(p.v, 0.1)), r: 4.5, fill: '#ffffff', stroke: '#0f172a', 'stroke-width': 1.5 });
        const tt = el('title', {}, `${Math.floor(p.k / 12)}-${String((p.k % 12) + 1).padStart(2, '0')}: ${t('median')} ${fmtUg(p.v)} µg/L (n=${p.n})`);
        tt.setAttribute('data-no-i18n', '');
        d.appendChild(tt);
        svg.appendChild(d);
    });
    const wrap = h('div', 'mt-2');
    wrap.appendChild(svg);
    return wrap;
}

function nutrientCsv(filtered) {
    const out = [['research_project', 'sample_id', 'date', 'area', 'latitude', 'longitude', 'salinity_ppt', 'total_n_ug_per_l', 'total_n_class', 'total_n_limits_ug_per_l',
        'total_p_ug_per_l', 'total_p_detection_flag', 'total_p_class', 'total_p_limits_ug_per_l', 'limits_used', 'not_classified_because']];
    filtered.forEach(s => {
        const a = nutrientClass(s, 'tn'), b = nutrientClass(s, 'totp'), any = a.cls !== null ? a : (b.cls !== null ? b : null);
        if (s.tn === null && s.totp === null && !s.totpFlag) return;
        out.push([campaignOf(s.project).title, s.id, s.date || '', s.area, s.lat, s.lng, s.salinity,
            s.tn === null ? '' : Math.round(s.tn * 1000 * 100) / 100, a.cls === null ? '' : NUT_CLASS_NAMES[a.cls], a.limits ? a.limits.join(' / ') : '',
            s.totp === null ? '' : s.totp, s.totpFlag, b.cls === null ? '' : NUT_CLASS_NAMES[b.cls], b.limits ? b.limits.join(' / ') : '',
            any ? (any.season === 'between' ? `between seasons (${BETWEEN_SEASONS})` : any.season) : '',
            [a.cls === null && s.tn !== null ? `total N: ${a.why}` : '', b.cls === null && (s.totp !== null || s.totpFlag) ? `total P: ${b.why}` : ''].filter(Boolean).join('; ')]);
    });
    return out;
}

// ---- the "Nutrients" tab ------------------------------------------------------------------------------------------------
function renderExploreNutrients() {
    const box = document.getElementById('exploreNutrients');
    if (!box) return;
    box.innerHTML = '';
    const key = nutParam, L = NUTRIENT_LIMITS[key];
    const shown = getFilteredEdna();
    const filtered = shown.filter(s => !nutrientsWithheld(s.project));   // "publish_nutrients": false (script.js)
    const held = [...new Set(shown.filter(s => nutrientsWithheld(s.project)).map(s => s.project))];
    const items = classified(filtered, key);
    const rerender = () => renderExploreNutrients();
    const head = (text) => h('h4', 'text-sm font-semibold uppercase tracking-wider text-uio-green mt-6 mb-2', text);

    const top = h('div', 'flex flex-wrap items-center gap-3');
    top.append(h('span', 'text-sm text-slate-300', 'Nutrient status'), nutToggle([['tn', 'Total N'], ['totp', 'Total P']], key, v => { nutParam = v; rerender(); }));
    box.appendChild(top);
    if (held.length) box.appendChild(h('p', 'text-xs text-amber-300 bg-amber-950/40 border border-amber-800 rounded px-2 py-1 mt-2',
        t('Nutrient data from {p} are not published yet: quality control is still in progress.',
          { p: held.map(p => I18N.tr(campaignOf(p).title)).join(', ') })));
    box.appendChild(h('p', 'text-xs text-slate-400 mt-2',
        t('Each sample is placed in a status class by the Norwegian limits for coastal water (Veileder 02:2018, salinity 18 or more). Summer limits are used for June–August and winter limits for December–February.') + ' ' +
        t(BETWEEN_SEASONS === 'interpolate' ? 'The months in between have no official limits: here the limits shift gradually between winter and summer, and those classes are only indicative.'
            : BETWEEN_SEASONS === 'average' ? 'The months in between have no official limits: here the average of the winter and summer limits is used, and those classes are only indicative.'
            : 'The months in between have no official limits, so samples from those months are not classified.')));
    box.appendChild(limitsTable(key));
    box.appendChild(h('p', 'text-[11px] text-slate-500 mt-1', 'The official method classifies the seasonal average of a water body. Single samples vary a lot, so read this as an indication and not as an official status.'));

    // what could not be classified
    const why = { 'no value': 0, flagged: 0, 'no date': 0, 'between seasons': 0 };
    filtered.forEach(s => { const c = nutrientClass(s, key); if (c.cls === null) why[c.why]++; });
    const lowSal = items.filter(x => x.s.salinity !== null && x.s.salinity < NUT_LOW_SALINITY).length;
    const notes = [];
    if (why['no date']) notes.push(t('{n} without a date (the season is unknown)', { n: why['no date'] }));
    if (why.flagged) notes.push(t('{n} with a flagged value', { n: why.flagged }));
    if (why['between seasons']) notes.push(t('{n} from months between the seasons', { n: why['between seasons'] }));
    if (why['no value']) notes.push(t('{n} without a measurement', { n: why['no value'] }));
    box.appendChild(h('p', 'text-xs text-slate-300 mt-3', t('{a} of {b} samples are classified.', { a: items.length, b: filtered.length }) + (notes.length ? ' ' + t('Not classified:') + ' ' + notes.join(', ') + '.' : '')));
    if (lowSal) box.appendChild(h('p', 'text-xs text-uio-lightorange mt-1', t(lowSal === 1 ? '{n} classified sample has a salinity below 18: the limits fit less well there.' : '{n} classified samples have a salinity below 18: the limits fit less well there.', { n: lowSal })));
    if (!items.length) { box.appendChild(h('p', 'text-sm text-slate-300 mt-5', 'No samples can be classified with the current filters.')); return; }

    // ---- status by year / season / month / area / group ----
    box.appendChild(head('Compare'));
    const byOpts = [['year', 'Years'], ['season', 'Seasons'], ['month', 'Months'], ['area', 'Areas']];
    if (locGroups.length) byOpts.push(['group', 'My groups']);
    if (!byOpts.some(o => o[0] === nutBy)) nutBy = 'year';
    box.appendChild(nutToggle(byOpts, nutBy, v => { nutBy = v; rerender(); }));
    let groups = nutGroups(items, nutBy).map(g => ({ ...g, sum: nutSummary(g.items) }));
    if (nutBy === 'area') groups.sort((a, b) => b.sum.med - a.sum.med || a.label.localeCompare(b.label, 'nb'));
    const tb = h('table', 'w-full text-xs mt-2');
    const hd = h('tr');
    [[nutBy === 'area' ? 'Area' : nutBy === 'group' ? 'Group' : 'Period', 'text-left'], ['Samples', 'text-right'], ['Classes of the samples', 'text-left'], ['Typical class', 'text-left'], ['Median (µg/L)', 'text-right'], ['Good or better', 'text-right']]
        .forEach(([x, al]) => hd.appendChild(h('th', `${al} text-slate-400 font-medium pb-1 pr-3`, x)));
    tb.appendChild(hd);
    groups.forEach(g => {
        const tr = h('tr', 'border-t border-slate-700/60');
        const name = h('td', 'py-1.5 pr-3 text-slate-100 whitespace-nowrap');
        const nameText = h('span', '', g.label);
        if (nutBy === 'month') nameText.setAttribute('data-no-i18n', '');
        name.appendChild(nameText);
        if (g.between) name.appendChild(star());
        const barTd = h('td', 'py-1.5 pr-3'); barTd.style.minWidth = '140px'; barTd.appendChild(classBar(g.sum.counts, 12));
        const typ = h('td', 'py-1.5 pr-3 font-semibold whitespace-nowrap', NUT_CLASS_NAMES[g.sum.typ]); typ.style.color = nutClassColor(g.sum.typ);
        tr.append(name, h('td', 'py-1.5 pr-3 text-right text-slate-300', String(g.sum.n)), barTd, typ,
            h('td', 'py-1.5 pr-3 text-right text-slate-300', g.sum.medText), h('td', 'py-1.5 pr-3 text-right text-slate-300', `${Math.round(100 * g.sum.good)} %`));
        tb.appendChild(tr);
    });
    const tw = h('div', 'overflow-x-auto'); tw.appendChild(tb); box.appendChild(tw);
    const foot = [];
    if (nutBy === 'area') foot.push(t('Areas are sorted by the median, highest first.'));
    if (groups.some(g => g.between)) foot.push(t('* months between the seasons: indicative limits.'));
    if (nutBy === 'group') foot.push(t('Only samples at the locations of your groups are shown.'));
    foot.push(t('Typical class = the middle class of the samples. Good or better = share of samples in the classes Very good and Good.'));
    box.appendChild(h('p', 'text-[11px] text-slate-500 mt-1', foot.join(' ')));

    // ---- area x time ----
    box.appendChild(head('Areas over time'));
    box.appendChild(nutToggle([['year', 'Years'], ['season', 'Seasons'], ['month', 'Months']], nutCols, v => { nutCols = v; rerender(); }));
    const cols = nutGroups(items, nutCols);
    const areas = nutGroups(items, 'area');
    const grid = h('table', 'text-xs mt-2');
    grid.style.borderCollapse = 'separate'; grid.style.borderSpacing = '2px';
    const gh = h('tr');
    gh.appendChild(h('th', 'text-left text-slate-400 font-medium pr-3', 'Area'));
    cols.forEach(c => {
        const th = h('th', 'text-slate-300 font-medium px-1 whitespace-nowrap');
        const tx = h('span', '', c.label);
        if (nutCols === 'month') tx.setAttribute('data-no-i18n', '');
        th.appendChild(tx);
        if (c.between) th.appendChild(star());
        gh.appendChild(th);
    });
    grid.appendChild(gh);
    const cellRow = (label, rowItems, bold) => {
        const tr = h('tr');
        tr.appendChild(h('td', `pr-3 whitespace-nowrap ${bold ? 'font-semibold text-white' : 'text-slate-200'}`, label));
        cols.forEach(c => {
            const cell = rowItems.filter(x => nutKey(x, nutCols).sort === c.sort);
            const td = h('td', 'text-center rounded px-1.5 py-1');
            td.style.minWidth = '46px';
            if (cell.length) {
                const sm = nutSummary(cell);
                td.style.background = nutClassColor(sm.typ); td.style.color = '#0b1220'; td.style.fontWeight = '600';
                td.textContent = sm.medText;
                td.setAttribute('data-no-i18n', '');
                td.title = `${label} · ${nutCols === 'month' ? c.label : I18N.tr(c.label)}: ${t('{n} samples', { n: sm.n })} · ${NUT_CLASS_NAMES.map((n, i) => (sm.counts[i] ? `${t(n)} ${sm.counts[i]}` : '')).filter(Boolean).join(', ')}`;
                if (sm.n > 1) { const sup = h('span', '', ` (${sm.n})`); sup.style.cssText = 'font-weight:400;font-size:10px;opacity:.75'; td.appendChild(sup); }
            } else { td.style.background = '#1e293b'; td.textContent = '·'; td.style.color = '#475569'; }
            tr.appendChild(td);
        });
        grid.appendChild(tr);
    };
    cellRow(t('All areas'), items, true);
    areas.forEach(a => cellRow(a.label === 'Unknown area' ? t('Unknown area') : a.label, a.items, false));
    const gw = h('div', 'overflow-x-auto'); gw.appendChild(grid); box.appendChild(gw);
    box.appendChild(h('p', 'text-[11px] text-slate-500 mt-1', 'Number = median in µg/L (number of samples in brackets). Colour = typical class of the samples in the cell. Hover over a cell for the details.'));

    // ---- over time, with a trend line ----
    box.appendChild(head('Over time'));
    box.appendChild(h('p', 'text-xs text-slate-400', t('Every sample at its date, on top of the class limits. White line = the median of each month (months with at least {n} samples), which shows the trend without being pulled by single odd samples. Click a point to open the sample.', { n: TREND_MIN_SAMPLES })));
    box.appendChild(timeChart(items, key));

    // ---- through the year ----
    box.appendChild(head('Through the year'));
    box.appendChild(h('p', 'text-xs text-slate-400', 'Every sample at its date, on top of the class limits of each month. Colour of the points = year. Click a point to open the sample.'));
    box.appendChild(seasonChart(items, key));
    const cl = h('div', 'flex flex-wrap gap-x-3 gap-y-1 text-[11px] text-slate-300 mt-1');
    NUT_CLASS_NAMES.forEach((n, i) => { const w = h('span', 'inline-flex items-center gap-1'); const sq = h('span', 'inline-block w-2.5 h-2.5 rounded-sm'); sq.style.background = NUT_CLASS_COLORS[i]; w.append(sq, h('span', '', n)); cl.appendChild(w); });
    box.appendChild(cl);

    // ---- download ----
    const dl = h('button', 'text-xs font-semibold px-3 py-1.5 rounded-md transition-colors bg-slate-700 hover:bg-slate-600 text-slate-100 mt-5', 'Download nutrient data with classes (CSV)');
    dl.type = 'button';
    dl.addEventListener('click', () => downloadCsv(`kysthjelperne_nutrient_classes_${new Date().toISOString().slice(0, 10)}.csv`, nutrientCsv(filtered)));
    box.appendChild(dl);
    box.appendChild(h('p', 'text-[11px] text-slate-500 mt-1', 'All samples of the current filters, with the class of Total N and Total P and the limits that were used.'));
}
