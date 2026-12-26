/* The permit of the reader.

   A permit that is not saved stays in this browser: { kind, a, active }.  `a`
   is the string of corpus.permits.Permit, and this file does not read it.  A
   saved permit is on the server, and web/views/permits.py answers for it.

   Events: `permit-told` is a new fact, from a click in the flowchart or in the
   bar.  `permit-changed` says that the server stored something. */
(function () {
    'use strict';
    const KEY = 'ccPermit';
    const SAVE_AFTER_LOGIN = 'ccPermitSave';

    function read() {
        try { return JSON.parse(localStorage.getItem(KEY)); } catch (e) { return null; }
    }
    function write(permit) {
        try {
            if (permit) localStorage.setItem(KEY, JSON.stringify(permit));
            else localStorage.removeItem(KEY);
        } catch (e) { /* No storage: the panel still answers. */ }
    }
    function flag(value) {
        try {
            const before = localStorage.getItem(SAVE_AFTER_LOGIN);
            if (value) localStorage.setItem(SAVE_AFTER_LOGIN, '1');
            else localStorage.removeItem(SAVE_AFTER_LOGIN);
            return before;
        } catch (e) { return null; }
    }
    const slot = () => document.querySelector('[data-permit-bar]');
    const bar = () => document.querySelector('.permit-bar');

    /* The bar has the CSRF token, so each POST goes through it. */
    function post(url, values) {
        return htmx.ajax('POST', url, { source: bar() || slot(), swap: 'none', values: values || {} });
    }
    /* What a request says about the permit in the browser.  Nothing: the server
       uses the selected permit of the account. */
    function active() {
        const mine = read();
        return mine && mine.active ? { kind: mine.kind, a: mine.a } : {};
    }

    async function refresh() {
        const place = slot();
        if (!place) return;
        const mine = read();
        if (!mine && !place.hasAttribute('data-signed-in')) {
            place.innerHTML = '';
        } else {
            const values = mine ? { kind: mine.kind, a: mine.a, active: mine.active ? 1 : 0 } : {};
            await htmx.ajax('GET', place.dataset.url, { target: place, swap: 'innerHTML', values: values });
            if (mine && mine.active && place.hasAttribute('data-signed-in') && flag(false)
                && bar() && bar().hasAttribute('data-may-save')) {
                save();
                return;
            }
        }
        fit();
        answerLines();
    }
    /* The bar is one row.  The facts that do not fit go behind "+2 more". */
    function fit() {
        const list = document.querySelector('.permit-bar ul');
        const more = list && list.querySelector('[data-permit-more]');
        if (!more) return;
        const rows = [...list.querySelectorAll('[data-permit-row]')];
        rows.forEach((row) => { row.hidden = false; });
        more.hidden = true;
        // The first fact always shows.  It gets shorter when it has no room.
        for (let last = rows.length - 1; last > 0 && list.scrollWidth > list.clientWidth; last -= 1) {
            rows[last].hidden = true;
            more.hidden = false;
            more.firstElementChild.textContent = `+${rows.length - last} more`;
        }
    }
    /* After the login that "Save" asked for.  The name is the default. */
    function save() {
        const mine = read();
        if (mine) post(slot().dataset.saveUrl, { kind: mine.kind, a: mine.a });
    }
    /* "Clear", and "None" in the list: the permit stays, and nothing uses it. */
    function select(value) {
        const mine = read();
        if (mine) write({ ...mine, active: value === 'browser' });
        if (value !== 'browser' && slot().hasAttribute('data-signed-in')) {
            return post(slot().dataset.selectUrl, { pk: value });  // answers "permit-changed"
        }
        reloadFlow();
        return refresh();
    }

    /* A modal is the <dialog> after its button.  "same-spot": its "Save" lies on
       the button, so a second click in the same place completes the save. */
    function put(card, left, top) {
        const most = (room, size) => Math.max(8, room - size - 8);
        card.style.left = `${Math.min(Math.max(8, left), most(document.documentElement.clientWidth, card.offsetWidth))}px`;
        card.style.top = `${Math.min(Math.max(8, top), most(innerHeight, card.offsetHeight))}px`;
    }
    function open(button) {
        const dialog = button.nextElementSibling;
        dialog.showModal();
        const text = dialog.querySelector('input[type=text]');
        if (text) { text.focus(); text.select(); }
        const at = button.getBoundingClientRect();
        const main = button.dataset.permitOpen === 'same-spot' && dialog.querySelector('[data-permit-primary]');
        if (!main) { put(dialog, at.left, at.bottom + 4); return; }

        const row = main.parentElement;
        row.classList.remove('is-start');
        dialog.classList.remove('is-flipped');
        main.style.margin = '';
        main.style.minWidth = `${at.width}px`;
        const off = (side) => main.getBoundingClientRect()[side] - at[side];
        const cover = () => {
            const box = dialog.getBoundingClientRect();
            put(dialog, box.left - off('left'), box.top - off('top'));
        };
        put(dialog, at.left, at.top);
        cover();
        // No room above the button: the field goes below it.
        if (Math.abs(off('top')) > 1) { dialog.classList.add('is-flipped'); cover(); }
        // No room at the left: "Save" comes first, and moves to its place.
        if (Math.abs(off('left')) > 1) {
            row.classList.add('is-start');
            main.style.marginRight = 'auto';
            main.style.marginLeft = `${Math.max(0, -off('left'))}px`;
        }
    }

    /* The popover after a link of the line: the name of the text or of the rule.
       The pointer or the focus opens it, and a click on a link follows it. */
    let leaving;
    const popped = () => document.querySelector('.permit-pop:popover-open');
    function pop(trigger) {
        clearTimeout(leaving);
        const card = trigger.nextElementSibling;
        if (card.matches(':popover-open')) return;
        card.showPopover();
        const at = trigger.getClientRects()[0];
        const below = at.bottom + 4 + card.offsetHeight < innerHeight;
        put(card, at.left, below ? at.bottom + 4 : at.top - 4 - card.offsetHeight);
    }
    function unpop() {
        clearTimeout(leaving);
        if (popped()) popped().hidePopover();
    }
    document.addEventListener('pointerover', (event) => {
        if (event.pointerType !== 'mouse') return;
        const trigger = event.target.closest('[data-permit-pop]');
        if (trigger) pop(trigger);
        else if (event.target.closest('.permit-pop')) clearTimeout(leaving);
        else if (popped()) { clearTimeout(leaving); leaving = setTimeout(unpop, 250); }
    });
    document.addEventListener('focusin', (event) => {
        if (event.target.matches('[data-permit-pop]:focus-visible')) pop(event.target);
        else if (popped() && !event.target.closest('.permit-pop')
            && event.target.nextElementSibling !== popped()) unpop();
    });
    // The popover does not move with the page.
    document.addEventListener('scroll', (event) => {
        if (popped() && !popped().contains(event.target)) unpop();
    }, true);

    /* A fold of the flowchart.  htmx loads its boxes on the first click. */
    function fold(button) {
        const row = button.closest('[data-permit-box]');
        const branch = row.nextElementSibling.querySelector(`:scope > [data-permit-branch=${button.dataset.permitFold}]`);
        branch.hidden = !branch.hidden;
        button.setAttribute('aria-expanded', String(!branch.hidden));
        if (flow()) history.replaceState(history.state, '', withFolds(location.href, flow()));
    }

    /* The page of the flowchart.  Its address holds the open folds, so a link to
       it, a toggle and a new answer all keep them. */
    const flow = () => document.querySelector('[data-permit-flow]');
    const openFolds = (place) => [...place.querySelectorAll('[data-permit-fold][aria-expanded=true]')]
        .filter((button) => button.offsetParent).map((button) => button.dataset.way);
    function withFolds(address, place) {
        const url = new URL(address, location.href);
        url.searchParams.delete('fold');
        openFolds(place).forEach((way) => url.searchParams.append('fold', way));
        return url.href;
    }
    function keepFolds(link) {
        link.href = withFolds(link.href, link.closest('[data-permit-panel], [data-permit-flow]'));
    }
    document.addEventListener('htmx:configRequest', (event) => {
        const place = flow();
        if (!place || !event.detail.path.startsWith(place.dataset.url)) return;
        const now = new URLSearchParams(location.search);
        event.detail.parameters.fold = openFolds(place);
        ['answers', 'rules'].forEach((name) => { if (now.has(name)) event.detail.parameters[name] = now.get(name); });
    });
    /* After a change in the bar. */
    function reloadFlow() {
        const place = flow();
        if (place) htmx.ajax('GET', place.dataset.url, { target: place, swap: 'innerHTML', values: { v: place.dataset.ref, ...active() } });
    }

    /* The answer on each line of the page, in one request. */
    let asked = 0;
    async function answerLines(onlyNew) {
        const lines = [...document.querySelectorAll('[data-permit-ref]')];
        const using = bar() && bar().hasAttribute('data-active');
        const wanted = using ? lines.filter((line) => !onlyNew || !line.dataset.permitAsked) : [];
        if (!using) lines.forEach((line) => show(line));
        if (!wanted.length) return;
        wanted.forEach((line) => { line.dataset.permitAsked = '1'; });
        const body = new URLSearchParams(active());
        new Set(wanted.map((line) => line.dataset.permitRef)).forEach((ref) => body.append('v', ref));
        const turn = onlyNew ? asked : (asked += 1);
        try {
            const response = await fetch(slot().dataset.linesUrl, { method: 'POST', body: body });
            const answers = response.ok ? await response.json() : {};
            // A newer permit already has its own request.
            if (turn === asked) wanted.forEach((line) => show(line, answers[line.dataset.permitRef]));
        } catch (e) { /* The line stays as it is. */ }
    }
    /* An empty answer: no rule applies to the permit, so nothing shows. */
    function show(line, answer) {
        line.hidden = answer === '';
        line.querySelector('[data-permit-answer]').innerHTML = answer || '';
        line.querySelector('[data-permit-general]').hidden = Boolean(answer);
        if (answer === undefined) delete line.dataset.permitAsked;
    }

    // A click in the flowchart of the page already has its answer.
    let flowIsNew = false;
    document.addEventListener('permit-told', (event) => {
        const { kind, a, url } = event.detail;
        flowIsNew = Boolean(event.target.closest('[data-permit-flow]'));
        if (url) {
            post(url, { kind: kind, a: a });  // answers "permit-changed"
        } else {
            write({ kind: kind, a: a, active: true });
            changed();
        }
    });
    function changed() {
        refresh();
        if (!flowIsNew) reloadFlow();
        flowIsNew = false;
    }
    document.addEventListener('permit-changed', (event) => {
        if (event.detail.forget) write(null);
        changed();
        // The links of the panel still hold the permit that was not saved.
        const panel = event.target.closest && event.target.closest('[data-permit-panel]');
        if (panel) load(panel);
    });
    /* A click outside a modal cancels it.  A drag that starts in the field and
       ends outside is not such a click. */
    let pressed = null;
    document.addEventListener('pointerdown', (event) => { pressed = event.target; }, true);
    document.addEventListener('keydown', (event) => {
        // Escape closes the modal or the popover only, and not the panel behind it.
        if (event.key === 'Escape' && (popped() || document.querySelector('[data-permit-dialog][open]'))) event.stopPropagation();
    }, true);
    document.addEventListener('htmx:afterRequest', (event) => {
        const dialog = event.target.closest && event.target.closest('[data-permit-dialog]');
        if (dialog && event.detail.successful) dialog.close();
    });
    document.addEventListener('click', async (event) => {
        const hit = (name) => event.target.closest(`[data-permit-${name}]`);
        if (event.target.matches('[data-permit-dialog]')) {
            if (pressed === event.target) event.target.close();
        } else if (event.target.matches('button[data-permit-pop]')) pop(event.target);
        else if (hit('fold')) fold(hit('fold'));
        else if (hit('flowchart')) keepFolds(hit('flowchart'));
        else if (hit('open')) open(hit('open'));
        else if (hit('cancel')) hit('cancel').closest('dialog').close();
        else if (hit('select')) {
            hit('select').closest('dialog').close();
            select(hit('select').dataset.permitSelect);
        } else if (hit('login')) {
            flag(true);
            hit('login').search = new URLSearchParams({ next: location.pathname + location.search });
        } else if (hit('new')) {
            // The first answer in a flowchart then starts the new permit.
            select('');
        } else if (hit('forget')) {
            write(null);
            refresh();
            reloadFlow();
        } else if (hit('clear')) {
            const panel = hit('clear').closest('[data-permit-panel]');
            await select('');
            load(panel);
        }
    }, true);  // Capture: the dialog of the panel stops its clicks.
    document.addEventListener('DOMContentLoaded', () => {
        refresh();
        if (!slot()) return;
        let width = 0;
        new ResizeObserver(([entry]) => {
            // The height follows the content, so only a new width counts.
            if (entry.contentRect.width !== width) { width = entry.contentRect.width; fit(); }
        }).observe(slot());
    });
    document.addEventListener('htmx:afterSettle', (event) => {
        if (event.target.querySelector && event.target.querySelector('[data-permit-ref]')) answerLines(true);
    });

    function load(panel) {
        return htmx.ajax('GET', panel.dataset.url, { target: panel, swap: 'innerHTML', values: active() });
    }
    window.ccPermit = { load: load };
})();
