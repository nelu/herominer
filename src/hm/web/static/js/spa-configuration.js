import {m, api, subscribe, errorMessage, searchBox, tableCard, withIcon, Modal, Editor} from './spa-common.js';

const root = '/configuration/';
const runtimeUrl = `${root}runtime`;
const textFile = name => !name.toLowerCase().endsWith('.json');
const display = value => value == null ? '—' : value === '' ? '""' : String(value);

export function Configuration() {
    let runtime, live = false, runtimeError, dispose, tab, group = '', query = '';
    let files, fileError, fileQuery = '', listing = 0, dialog;
    const lifetime = new AbortController();
    const request = (url, options) => api(url, {...options, signal: lifetime.signal});

    async function loadFiles() {
        const id = ++listing;
        try {
            const result = await request(root);
            if (id === listing) { files = result; fileError = null; }
        } catch (error) {
            if (id === listing && !lifetime.signal.aborted) fileError = error.message;
        }
        m.redraw();
    }

    function selectTab({attrs}) {
        const next = attrs.tab === 'files' ? 'files' : 'runtime';
        if (next === 'files' && tab !== next) loadFiles();
        if (tab !== next) dialog = null;
        tab = next;
    }

    function applySnapshot(data) {
        if (!runtime || data.revision >= runtime.revision) runtime = data;
        runtimeError = null;
    }

    async function loadRuntime() {
        const previous = runtime;
        try {
            const data = await request(runtimeUrl);
            if (runtime === previous) applySnapshot(data);
        } catch (error) {
            if (!runtime && !lifetime.signal.aborted) runtimeError = error.message;
        }
        m.redraw();
    }

    async function editFile(name) {
        const selection = dialog = {name, text: textFile(name), loading: true};
        try {
            const data = await request(root + encodeURIComponent(name));
            selection.value = selection.text ? data.content ?? '' : JSON.stringify(data, null, 2);
        } catch (error) { selection.error = error.message; }
        selection.loading = false;
        m.redraw();
    }

    async function saveFile(event, selection) {
        event.preventDefault();
        if (selection.busy || !selection.editor) return;
        selection.error = null;
        try {
            const raw = selection.editor.getValue();
            const content = selection.text ? {content: raw, format: 'text'} : JSON.parse(raw);
            const name = selection.name.trim();
            selection.busy = true;
            const url = selection.create ? root : root + encodeURIComponent(name);
            await request(url, selection.create ? {method: 'POST', body: {name, content}} : {method: 'PUT', body: content});
            if (dialog === selection) dialog = null;
            if (!lifetime.signal.aborted && tab === 'files') loadFiles();
        } catch (error) { selection.error = error.message; }
        selection.busy = false;
        m.redraw();
    }

    async function resetFile(name) {
        if (!confirm(`Reset ${name} to empty and disable its bundled default?`)) return;
        try {
            await request(root + encodeURIComponent(name), {method: 'DELETE'});
            if (!lifetime.signal.aborted && tab === 'files') loadFiles();
        } catch (error) { if (!lifetime.signal.aborted) fileError = error.message; }
        m.redraw();
    }

    async function saveRuntime(event, selection) {
        event.preventDefault();
        if (selection.busy) return;
        const {option, value} = selection;
        selection.error = null;
        selection.busy = true;
        try {
            const updated = await request(runtimeUrl, {method: 'PUT', body: {
                group: option.group, name: option.name,
                value: option.type === 'integer' ? Number(value) : value,
            }});
            // The socket pushes the full snapshot. This also covers a failed socket connection.
            if (!runtime || runtime.revision < updated.revision) await loadRuntime();
            if (dialog === selection) dialog = null;
        } catch (error) { selection.error = error.message; }
        selection.busy = false;
        m.redraw();
    }

    function fileView() {
        const rows = Object.entries(files || {}).filter(([name]) => name.toLowerCase().includes(fileQuery.toLowerCase()));
        return [
            errorMessage(fileError),
            tableCard('Component Files', m('.d-flex.flex-wrap.gap-2', [
                m('.flex-grow-1', searchBox('Search configurations…', fileQuery, value => fileQuery = value)),
                m('button.btn.btn-success.text-nowrap', {onclick: () => dialog = {create: true, name: '', value: '{}'}}, withIcon('plus-circle', 'New Config')),
            ]), m('table.table.table-striped.table-hover.align-middle.mb-0', [
                m('thead', m('tr', ['Name', 'Tasks', 'Actions'].map(label => m('th', {scope: 'col'}, label)))),
                m('tbody', rows.length ? rows.map(([name, data]) => m('tr', {key: name}, [
                    m('td', name), m('td', textFile(name) ? '—' : Object.keys(data.tasks || {}).length),
                    m('td', m('.d-flex.gap-2', [m('button.btn.btn-sm.btn-outline-primary', {
                        'aria-label': `Edit ${name}`, onclick: () => editFile(name)}, withIcon('pencil', 'Edit')),
                    m('button.btn.btn-sm.btn-outline-danger.text-nowrap', {'aria-label': `Reset ${name}`, onclick: () => resetFile(name)}, withIcon('trash', 'Reset'))])),
                ])) : m('tr', m('td.text-muted', {colspan: 3}, files ? 'No matching configurations' : 'Loading configurations…'))),
            ])),
        ];
    }

    function runtimeView() {
        const options = runtime?.options || [];
        const groups = [...new Set(options.map(option => option.group))].sort();
        const rows = options.filter(option => (!group || option.group === group) &&
            [option.group, option.name, option.env, display(option.value), display(option.default)]
                .some(value => value?.toLowerCase().includes(query.toLowerCase())))
            .sort((a, b) => a.group.localeCompare(b.group) || a.name.localeCompare(b.name));
        return [
            m('p', 'Effective settings for this process. Hot changes apply immediately and are lost on restart.'),
            m('p.text-muted', {role: 'status'}, [live ? 'Socket connected' : 'Socket disconnected',
                runtime ? ` · Revision ${runtime.revision}` : ' · Loading runtime values…']),
            errorMessage(runtimeError),
            tableCard('Application Settings', m('.d-flex.flex-wrap.gap-2', [
                m('.flex-grow-1', searchBox('Search runtime options…', query, value => query = value)),
                m('select.form-select.w-auto', {'aria-label': 'Configuration group', value: group,
                    onchange: event => group = event.target.value}, [m('option', {value: ''}, 'All groups'),
                    groups.map(name => m('option', {value: name}, name))]),
            ]), m('table.table.table-striped.table-hover.align-middle.mb-0', [
                m('thead', m('tr', ['Group', 'Option', 'Current value', 'Default value', 'Environment', 'Scope', 'Actions']
                    .map(label => m('th', {scope: 'col'}, label)))),
                m('tbody', rows.length ? rows.map(option => m('tr', {key: `${option.group}.${option.name}`}, [
                    m('td', option.group), m('td', m('code', option.name)),
                    m('td.runtime-value', [display(option.value), option.value !== option.default &&
                        m('span.badge.text-bg-info.ms-2', 'Overridden')]),
                    m('td.runtime-value', display(option.default)), m('td', m('code', option.env ?? '—')),
                    m('td', option.hot ? 'Hot' : `${option.restart} restart`),
                    m('td', option.hot && m('button.btn.btn-sm.btn-outline-primary', {
                        'aria-label': `Edit ${option.group}.${option.name}`,
                         onclick: () => dialog = {option, value: option.value ?? ''}}, withIcon('pencil', 'Edit'))),
                ])) : m('tr', m('td.text-muted', {colspan: 7}, runtime ? 'No matching options' : 'Loading runtime values…'))),
            ])),
        ];
    }

    function editorDialog(selection) {
        const close = () => { if (dialog === selection) dialog = null; };
        if (selection.option) {
            const {option} = selection;
            return m(Modal, {title: `Edit ${option.group}.${option.name}`, onclose: close},
                m('form', {onsubmit: event => saveRuntime(event, selection)}, [
                    m('label.form-label', {for: 'runtime-edit-value'}, 'Value'),
                    option.type === 'boolean' ? m('select#runtime-edit-value.form-select', {
                        value: String(selection.value), onchange: event => selection.value = event.target.value === 'true',
                    }, [m('option', {value: 'true'}, 'true'), m('option', {value: 'false'}, 'false')]) :
                        m('input#runtime-edit-value.form-control', {type: option.type === 'integer' ? 'number' : 'text',
                            step: option.type === 'integer' ? '1' : undefined, required: option.type === 'integer',
                            value: selection.value, oninput: event => selection.value = event.target.value}),
                    m('p.form-text', `Resolved default: ${display(option.default)}`), errorMessage(selection.error),
                    m('button.btn.btn-primary.mt-2', {type: 'submit', disabled: selection.busy}, 'Apply'),
                ]));
        }
        return m(Modal, {title: selection.create ? 'New Configuration' : `Edit Configuration: ${selection.name}`, onclose: close},
            m('form', {onsubmit: event => saveFile(event, selection)}, [
                selection.create && [m('label.form-label', {for: 'file-name'}, 'Config name'),
                    m('input#file-name.form-control.mb-2', {required: true, value: selection.name,
                        oninput: event => selection.name = event.target.value})],
                m('p', selection.text ? 'Content (text)' : 'Content (JSON)'),
                selection.loading ? m('p', 'Loading…') : selection.value !== undefined && m(Editor, {
                    value: selection.value, text: selection.text, onready: editor => selection.editor = editor,
                    onerror: message => selection.error = message,
                }),
                errorMessage(selection.error),
                m('button.btn.btn-primary.mt-2', {type: 'submit', disabled: selection.busy || !selection.editor}, 'Save'),
            ]));
    }

    return {
        oninit(vnode) {
            selectTab(vnode);
            loadRuntime();
            dispose = subscribe('configuration', {
                configuration_snapshot: applySnapshot,
                configuration_files_changed: () => { if (tab === 'files') loadFiles(); },
            }, connected => {
                if (connected && runtime) {
                    // A restarted server may send a lower revision than the previous connection.
                    runtime = null;
                    if (tab === 'files') loadFiles();
                }
                live = connected;
            });
        },
        onbeforeupdate(vnode) { selectTab(vnode); },
        onremove() { lifetime.abort(); dispose(); },
        view: () => m('section', [
            m('h2', 'Configurations'),
            m('nav.nav.nav-pills.mb-3', {'aria-label': 'Configuration views'}, [
                ['runtime', root, 'Runtime Values', 'gear'], ['files', `${root}?tab=files`, 'Configuration Files', 'list'],
            ].map(([key, href, label, glyph]) => m(m.route.Link, {href, class: `nav-link${tab === key ? ' active' : ''}`,
                'aria-current': tab === key ? 'page' : undefined}, withIcon(glyph, label)))),
            tab === 'runtime' ? runtimeView() : fileView(),
            dialog && editorDialog(dialog),
        ]),
    };
}
