// Search-page client behaviour: HTMX 429 handling, example-query chips,
// auto-run for ?q= links, KaTeX math rendering, popstate reload, engagement
// beacons, and Alpine component factories (ccBuilding, ccDatum).
//
// Loaded synchronously in <head> before Alpine (defer) so global factories
// (ccBuilding, ccDatum, ccPostEvent, ccRecordView) are defined when Alpine
// initialises. Listeners that touch document.body or DOM nodes wait for
// DOMContentLoaded via onReady().

function onReady(fn) {
    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', fn);
    } else {
        fn();
    }
}

// Engagement beacon — single poster shared by the results list. Auto-attaches
// the originating search id (stashed in #cc-search-id by the results partial)
// unless the caller set one. Failures are swallowed so tracking never blocks
// an interaction.
window.ccPostEvent = function (body) {
    try {
        if (!('search_id' in body)) {
            const sid = parseInt(document.getElementById('cc-search-id')?.dataset.searchId || '', 10);
            body.search_id = Number.isInteger(sid) ? sid : null;
        }
        fetch('/api/event', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            credentials: 'same-origin',
            keepalive: true,
            body: JSON.stringify(body),
        }).catch(() => {});
    } catch (e) { /* never fatal */ }
};

// Fired when a result row (or grouped child) is expanded in the list — the
// inline accordion has no server round-trip of its own, so this is the only
// capture point for "user opened this provision in the results".
window.ccRecordView = function (result) {
    window.ccPostEvent({
        event_type: 'provision_version_view',
        object_type: 'CodeEditionProvision',
        context: {
            surface: 'results_expand',
            code: (result && result.code) || '',
            provision_id: (result && result.provision_id) || '',
            division: (result && result.division) || '',
        },
    });
};

// The BUILDING control, beside ccDatum and built the same way: a named
// factory here, a json_script blob for what it cannot see, and a bare
// x-data="ccBuilding()" on the form. It reads its OWN initial state off the
// form's inputs so the markup is the single source of truth.
window.ccBuilding = function () {
    const raw = document.getElementById('cc-building-data');
    const data = raw ? JSON.parse(raw.textContent) : {};
    const windows = data.windows || [];
    const labels = data.labels || {};
    const sqftPerM2 = data.sqftPerM2;
    const form = document.getElementById('search-form');
    const field = function (name) {
        const el = form ? form.querySelector('[name="' + name + '"]') : null;
        return el ? el.value : '';
    };

    return {
        buildingOpen: false,
        occupancy: field('occupancy'),
        storeys: field('storeys'),
        area: field('area'),
        areaUnit: field('area_unit') || 'm2',
        asOf: field('date'),

        // The parser's reading of the query, announced by the search
        // response. It fills a blank and never overwrites a choice — the
        // server guards this too, and both guards are deliberate.
        adopt(occupancy) {
            if (!this.occupancy) { this.occupancy = occupancy; }
        },

        get buildingLabel() {
            if (!this.occupancy) return 'Any';
            let text = labels[this.occupancy] || this.occupancy;
            if (this.storeys) {
                text += ', ' + this.storeys + ' storey' + (this.storeys == 1 ? '' : 's');
            }
            return text;
        },

        // A size is asked for only where a size decides, on the date being
        // searched: a retirement home is sized before 1 July 2017 and
        // unsized after it. A blank occupancy asks for nothing, because
        // the parser has not read the query yet.
        get sizeMatters() {
            if (!this.occupancy) return false;
            return windows.some((w) =>
                (!w.from || this.asOf >= w.from) &&
                (!w.until || this.asOf < w.until) &&
                w.sized.indexOf(this.occupancy) !== -1);
        },

        // The figure in the other unit, so a reader who typed square feet
        // into a metric box can see it. Uses the server's own factor, or
        // the check would be done by different arithmetic than the ranking.
        get areaOther() {
            const n = parseFloat(this.area);
            if (!n || n <= 0 || !sqftPerM2) return '';
            return this.areaUnit === 'sqft'
                ? Math.round(n / sqftPerM2).toLocaleString() + ' m2'
                : Math.round(n * sqftPerM2).toLocaleString() + ' sq ft';
        },
    };
};

// Relevance-datum control (results header). Lives here, not in the results
// partial, because htmx re-swaps that partial on every search and a
// component factory must already exist when Alpine initialises the new
// markup. Reads its data from the json_script block the partial emits.
window.ccDatum = function (root) {
    const raw = document.getElementById('cc-datum-data');
    const data = raw ? JSON.parse(raw.textContent) : { buckets: [], width: 0.05 };
    const width = data.width || 0.05;
    const buckets = data.buckets || [];
    const peak = Math.max.apply(null, buckets.concat([1]));
    const total = buckets.reduce(function (a, b) { return a + b; }, 0);

    const maxScore = Math.max(width, buckets.length * width);
    const at = Math.min(data.threshold || 0, maxScore);

    return {
        threshold: at,
        initial: at,
        maxScore: maxScore,
        bars: buckets.map(function (count, i) {
            return {
                centre: (i + 0.5) * width,
                height: count === 0 ? 0 : Math.max(3, Math.sqrt(count / peak) * 100),
            };
        }),
        get linePct() {
            return Math.min(100, (this.threshold / this.maxScore) * 100);
        },
        get defaultPct() {
            return (data.default / this.maxScore) * 100;
        },
        get kept() {
            if (this.threshold === this.initial) return data.keptExact;
            const self = this;
            return buckets.reduce(function (n, count, i) {
                return n + ((i + 0.5) * width >= self.threshold ? count : 0);
            }, 0);
        },
        get dropped() {
            return total - this.kept;
        },
        setFromPointer(event) {
            const plot = root.querySelector('[data-datum-plot]');
            const box = plot.getBoundingClientRect();
            const atScore = ((event.clientX - box.left) / box.width) * this.maxScore;
            this.threshold = Math.round(Math.min(this.maxScore, Math.max(0, atScore)) * 100) / 100;
        },
        grab(event) {
            this.dragging = true;
            event.currentTarget.setPointerCapture(event.pointerId);
            this.setFromPointer(event);
        },
        drag(event) {
            if (this.dragging) this.setFromPointer(event);
        },
        release(event) {
            if (!this.dragging) return;
            this.dragging = false;
            if (this.threshold === this.initial) return;
            const input = root.querySelector('#cc-datum-range');
            input.value = this.threshold;
            input.dispatchEvent(new Event('change', { bubbles: true }));
        },
        dragging: false,
    };
};

// Permalink / regulation links inside results navigate to server-rendered
// pages that already record the view server-side — we only need to tag them
// with the originating search id so that capture attributes back to it.
function decorateResultLinks() {
    const sid = parseInt(document.getElementById('cc-search-id')?.dataset.searchId || '', 10);
    if (!Number.isInteger(sid)) return;
    const area = document.getElementById('results-area');
    if (!area) return;
    area.querySelectorAll('a[href^="/provision/"], a[href^="/regulation/"]').forEach(function (a) {
        try {
            const url = new URL(a.getAttribute('href'), window.location.origin);
            if (!url.searchParams.has('search_id')) {
                url.searchParams.set('search_id', String(sid));
                a.setAttribute('href', url.pathname + url.search + url.hash);
            }
        } catch (e) { /* leave the href untouched */ }
    });
}

// Browser Back moves the address to an earlier search; reload so the page
// runs whatever the address says and never shows one search while the URL
// names another.
window.addEventListener('popstate', function () {
    location.reload();
});

// Example-query chips: fill the query box and run the search through the
// normal form path, so the loading spinner + hx-post behave exactly as a
// typed-and-submitted search would. Delegated so it also covers chips in
// any future re-rendered empty state.
document.addEventListener('click', function (e) {
    const chip = e.target.closest('[data-example-query]');
    if (!chip) return;
    const form = document.querySelector('form[hx-post]');
    const input = document.getElementById('query');
    if (!form || !input) return;
    input.value = chip.getAttribute('data-example-query');
    // If the example names a date, set the AS-OF picker to match — the
    // picker is the date the search actually uses, so without this the
    // "2016" in the chip text would be ignored.
    const exDate = chip.getAttribute('data-example-date');
    if (exDate) {
        const dateInput = form.querySelector('input[name="date"]');
        if (dateInput) dateInput.value = exDate;
    }
    document.getElementById('results-area').innerHTML =
        document.getElementById('loading-tpl').innerHTML;
    htmx.trigger(form, 'submit');
});

// Render any <math> LaTeX tags in newly loaded content (Surya OCR output).
document.addEventListener('htmx:afterSettle', function (e) {
    if (typeof renderMathInElement === 'function') {
        renderMathInElement(e.detail.elt, {
            delimiters: [{ left: '<math>', right: '</math>', display: false }],
        });
    }
});

// Source-link beacon for the results list (capture phase so Alpine @click.stop
// on "ext" citation links cannot suppress the beacon).
document.addEventListener('click', function (e) {
    const a = e.target.closest && e.target.closest('#results-area a[href]');
    if (!a) return;
    let url;
    try {
        url = new URL(a.getAttribute('href'), window.location.origin);
    } catch (err) { return; }
    if (url.origin === window.location.origin) return;
    window.ccPostEvent({
        event_type: 'result_link_click',
        object_type: 'Regulation',
        context: {
            surface: 'source_link',
            href: url.href,
            label: (a.innerText || '').trim().slice(0, 60),
        },
    });
}, true);

onReady(function () {
    // Allow HTMX to swap the response body on 429 (rate limit) so the
    // notification banner replaces the loading spinner.
    document.body.addEventListener('htmx:beforeSwap', function (evt) {
        if (evt.detail.xhr.status === 429) {
            evt.detail.shouldSwap = true;
            evt.detail.isError = false;
        }
    });

    document.body.addEventListener('htmx:afterSettle', function (e) {
        if (e.target && e.target.closest && e.target.closest('#results-area')) {
            decorateResultLinks();
        }
    });

    // A link that carries ?q= runs its own search, so a reader who follows one
    // from the front page, from their history, or out of an email lands on results
    // rather than on a filled-in box.
    if (document.querySelector('[data-autorun-search]')) {
        const form = document.querySelector('[hx-post]');
        if (form) {
            document.getElementById('results-area').innerHTML =
                document.getElementById('loading-tpl').innerHTML;
            htmx.trigger(form, 'submit');
        }
    }
});
