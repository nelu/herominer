import {m, api, errorMessage, searchBox, sortedRows, sortableHeading, tableCard, statusDot,
    withIcon, Modal, Editor} from './spa-common.js';

const root = '/heroes/';
const columns = [['status', 'Status'], ['name', 'Name'], ['level', 'Level'], ['stars', 'Stars'],
    ['power', 'Power'], ['xp', 'XP'], ['slotsColor', 'Slots Color Level'], ['last_update', 'Last Update']];

function valueFor(value, key) {
    if (value == null || value === '' || (key === 'last_update' && Number(value) === 0)) return '—';
    if (key === 'last_update' && Number.isFinite(Number(value))) return new Date(Number(value) * 1000).toLocaleString();
    return String(value);
}

function heroDetails(hero) {
    return [
        m('dl.row', columns.map(([key, label]) => [m('dt.col-sm-4', label), m('dd.col-sm-8', valueFor(hero[key], key))])),
        [['Stats', hero.stats], ['Artifacts', hero.artifacts], ['Skills', hero.skills], ['Equipment', hero.slots],
            ['Skins', hero.skins], ['Glyphs', hero.glyphs], ['Ascension', hero.ascension]].map(([label, value]) =>
            value && m('details.mb-2', [m('summary', label), m('pre.bg-light.p-2', JSON.stringify(value, null, 2))])),
    ];
}

export function Heroes() {
    const lifetime = new AbortController();
    const request = (url, options) => api(url, {...options, signal: lifetime.signal});
    let rows, error, query = '', sort, updated, loading = false, autoRefresh, routeKey, dialog;

    async function load() {
        if (loading) return;
        loading = true;
        error = null;
        try {
            const data = await request(root);
            rows = Object.entries(data).map(([slug, hero]) => ({...hero, slug, name: hero.name || slug,
                slotsColor: hero.slots?.color_lvl}));
            updated = new Date();
        } catch (problem) { if (!lifetime.signal.aborted) error = problem.message; }
        loading = false;
        m.redraw();
    }

    function syncModal({attrs: {mode, slug}}) {
        const key = mode ? `${mode}:${slug ?? ''}` : '';
        if (routeKey === key) return;
        routeKey = key;
        if (mode === 'create') {
            dialog = {key, create: true, value: JSON.stringify({name: '', id: null}, null, 2)};
        } else if (mode === 'edit') {
            const selection = dialog = {key, slug, loading: true};
            request(root + encodeURIComponent(slug)).then(data => {
                selection.value = JSON.stringify(data, null, 2);
            }).catch(problem => { selection.error = problem.message; }).finally(() => {
                selection.loading = false;
                m.redraw();
            });
        } else {
            dialog = null;
        }
    }

    function close(selection, saved = false) {
        if (dialog !== selection) return;
        dialog = null;
        if (!selection.hero) {
            if (!saved && history.state?.openedFromHeroes) history.back();
            else m.route.set(root, null, {replace: true});
        }
    }

    async function save(event, selection) {
        event.preventDefault();
        if (selection.busy || !selection.editor) return;
        selection.error = null;
        try {
            const body = JSON.parse(selection.editor.getValue());
            if (!body || Array.isArray(body) || typeof body !== 'object') throw new Error('Hero data must be a JSON object');
            selection.busy = true;
            await request(selection.create ? root : root + encodeURIComponent(selection.slug),
                {method: selection.create ? 'POST' : 'PUT', body});
            close(selection, true);
            if (!lifetime.signal.aborted) load();
        } catch (problem) { selection.error = problem.message; }
        selection.busy = false;
        m.redraw();
    }

    async function remove(hero) {
        if (!confirm(`Delete the saved record for ${hero.name}?`)) return;
        try {
            await request(root + encodeURIComponent(hero.slug), {method: 'DELETE'});
            if (!lifetime.signal.aborted) load();
        } catch (problem) { if (!lifetime.signal.aborted) error = problem.message; }
        m.redraw();
    }

    function renderDialog(selection) {
        const title = selection.hero ? `Hero Details: ${selection.hero.name}` :
            selection.create ? 'New Hero' : `Edit Hero: ${selection.slug}`;
        return m(Modal, {key: selection.key, title, onclose: () => close(selection)}, selection.hero ? heroDetails(selection.hero) :
            m('form', {onsubmit: event => save(event, selection)}, [
                selection.create && m('p', 'Enter a hero name and the numeric game ID.'),
                selection.loading ? m('p', 'Loading hero…') : selection.value !== undefined && m(Editor, {
                    value: selection.value, onready: editor => selection.editor = editor,
                    onerror: message => selection.error = message,
                }), errorMessage(selection.error),
                m('button.btn.btn-primary.mt-2', {type: 'submit', disabled: selection.busy || !selection.editor}, 'Save'),
            ]));
    }

    return {
        oninit(vnode) { syncModal(vnode); load(); },
        onbeforeupdate(vnode) { syncModal(vnode); },
        onremove() { lifetime.abort(); clearInterval(autoRefresh); },
        view() {
            const visible = sortedRows((rows || []).filter(hero => columns.some(([key]) =>
                valueFor(hero[key], key).toLowerCase().includes(query.toLowerCase()))), sort);
            return m('section', [
                m('h2', 'Heroes List'),
                m('.d-flex.flex-wrap.gap-2.mb-2', [
                    m('button.btn.btn-outline-primary', {disabled: loading, onclick: load}, withIcon('arrow-clockwise', 'Refresh')),
                    m('button.btn.btn-outline-primary', {'aria-pressed': Boolean(autoRefresh), class: autoRefresh ? 'active' : '',
                        onclick() {
                            if (autoRefresh) { clearInterval(autoRefresh); autoRefresh = null; }
                            else { load(); autoRefresh = setInterval(load, 60000); }
                         }}, 'Auto-refresh'),
                    m('button.btn.btn-success', {onclick: () => m.route.set(`${root}create`, null,
                        {state: {openedFromHeroes: true}})}, withIcon('plus-circle', 'New Hero')),
                ]),
                m('p.text-muted', {role: 'status'}, updated ? `Last updated: ${updated.toLocaleTimeString()}` : 'Loading heroes…'),
                errorMessage(error),
                tableCard('Heroes Overview', m('.col-12.col-sm-6', searchBox('Search heroes…', query, value => query = value)),
                    m('table.table.table-striped.table-hover.align-middle.mb-0', [
                    m('thead', m('tr', [columns.map(col => sortableHeading(col, sort, value => sort = value)), m('th', 'Actions')])),
                    m('tbody', visible.length ? visible.map(hero => m('tr', {key: hero.slug}, [
                        columns.map(([key]) => m('td', key === 'status' ? [
                            statusDot(hero.status === 'available' ? 'success' : 'secondary'), valueFor(hero[key], key),
                        ] : valueFor(hero[key], key))),
                        m('td', m('.d-flex.gap-2', [
                            m('button.btn.btn-sm.btn-outline-primary.text-nowrap', {onclick: () => dialog = {key: 'details', hero}}, withIcon('eye', 'Details')),
                            m('button.btn.btn-sm.btn-outline-primary', {onclick: () => m.route.set(`${root}edit/${encodeURIComponent(hero.slug)}`,
                                null, {state: {openedFromHeroes: true}})}, withIcon('pencil', 'Edit')),
                            m('button.btn.btn-sm.btn-outline-danger.text-nowrap', {onclick: () => remove(hero)}, withIcon('trash', 'Delete')),
                        ])),
                    ])) : m('tr', m('td.text-muted', {colspan: 9}, rows ? 'No matching heroes' : 'Loading heroes…'))),
                ])),
                m('div', dialog ? [renderDialog(dialog)] : []),
            ]);
        },
    };
}
