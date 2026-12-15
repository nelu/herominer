export const m = window.m;
export const socket = window.io({transports: ['websocket']});

export async function api(url, {method = 'GET', body, signal} = {}) {
    const response = await fetch(url, {
        method, signal, cache: 'no-store',
        headers: {Accept: 'application/json', ...(body === undefined ? {} : {'Content-Type': 'application/json'})},
        body: body === undefined ? undefined : JSON.stringify(body),
    });
    const data = await response.json().catch(() => null);
    if (!response.ok) {
        const message = data?.scope ? `${data.scope} restart required` : data?.error;
        throw new Error(message || `Request failed (${response.status})`);
    }
    return data;
}

export function subscribe(room, events, connection = () => {}) {
    const handlers = Object.entries(events).map(([event, receive]) => [event, data => {
        receive(data);
        m.redraw();
    }]);
    const start = () => {
        connection(true);
        socket.emit(`${room}_subscribe`);
        m.redraw();
    };
    const disconnected = () => {
        connection(false);
        m.redraw();
    };
    for (const [event, handler] of handlers) socket.on(event, handler);
    socket.on('connect', start);
    socket.on('disconnect', disconnected);
    socket.on('connect_error', disconnected);
    if (socket.connected) start();
    else disconnected();
    return () => {
        if (socket.connected) socket.emit(`${room}_unsubscribe`);
        for (const [event, handler] of handlers) socket.off(event, handler);
        socket.off('connect', start);
        socket.off('disconnect', disconnected);
        socket.off('connect_error', disconnected);
    };
}

export function searchBox(label, value, change) {
    return m('.input-group', [
        m('input.form-control', {type: 'search', 'aria-label': label, placeholder: label,
            value, oninput: event => change(event.target.value)}),
        m('button.btn.btn-outline-secondary', {type: 'button', title: 'Clear search',
            'aria-label': `Clear ${label.toLowerCase().replace(/…$/, '')}`, disabled: !value,
            onclick: () => change('')}, icon('x')),
    ]);
}

export const icon = (name, spacing = '') => m('i', {
    class: `bi bi-${name}${spacing ? ` ${spacing}` : ''}`, 'aria-hidden': 'true',
});

export const withIcon = (name, label) => [icon(name, 'me-2'), label];

export function tableCard(title, controls, table) {
    return m('.card.mb-4', [
        m('.card-header.bg-light.d-flex.flex-wrap.justify-content-between.align-items-center.gap-2', [
            m('h3.h5.mb-0', title), controls,
        ]),
        m('.card-body', m('.table-responsive', table)),
    ]);
}

export const statusDot = color => m('span.status-indicator.d-inline-block.rounded-circle.me-2.align-middle', {
    class: `bg-${color}`, 'aria-hidden': 'true',
});

export const errorMessage = error => error && m('div.alert.alert-danger', {role: 'alert'}, error);

export function sortedRows(rows, sort) {
    if (!sort) return rows;
    const {field, direction} = sort;
    return [...rows].sort((a, b) => direction * String(a[field] ?? '').localeCompare(
        String(b[field] ?? ''), undefined, {numeric: true, sensitivity: 'base'}));
}

export function sortableHeading([field, label], sort, change) {
    const direction = sort?.field === field ? sort.direction : 0;
    return m('th', {scope: 'col', 'aria-sort': direction === 1 ? 'ascending' : direction === -1 ? 'descending' : 'none'},
        m('span.btn-link.link-dark.p-0', {
            onclick: () => change({field, direction: direction === 1 ? -1 : 1})},
        [label, icon(direction === 1 ? 'sort-up' : direction === -1 ? 'sort-down' : 'arrow-down-up', 'ms-1 text-muted')]));
}

// Bootstrap owns visibility, backdrop and focus. Without .fade, hide() cleans
// these up synchronously even if a route removes the modal while it's open.
export function Modal() {
    let instance, onHidden, opener;
    function hide(dom) {
        dom.removeEventListener('hidden.bs.modal', onHidden);
        instance.hide();
        if (opener?.isConnected) opener.focus();
    }
    return {
        oncreate({dom, attrs}) {
            opener = document.activeElement;
            onHidden = () => { attrs.onclose(); m.redraw(); };
            dom.addEventListener('hidden.bs.modal', onHidden);
            instance = new window.bootstrap.Modal(dom);
            instance.show();
        },
        onremove({dom}) { hide(dom); instance.dispose(); },
        view({attrs, children}) {
            return m('div.modal', {tabindex: -1, 'aria-labelledby': 'spa-modal-title'},
                m('div.modal-dialog.modal-lg.modal-dialog-scrollable', m('div.modal-content', [
                    m('div.modal-header', [m('h2.modal-title.fs-5#spa-modal-title', attrs.title),
                        m('button.btn-close', {type: 'button', 'aria-label': 'Close', 'data-bs-dismiss': 'modal'})]),
                    m('div.modal-body', children),
                ])));
        },
    };
}

let aceReady;
function loadAce() {
    return aceReady ??= new Promise((resolve, reject) => {
        const script = document.createElement('script');
        script.src = '/static/js/ace.js';
        script.onload = () => resolve(window.ace);
        script.onerror = () => { aceReady = undefined; script.remove(); reject(new Error('Could not load the editor')); };
        document.head.append(script);
    });
}

export function Editor() {
    let editor, removed = false;
    return {
        async oncreate({dom, attrs}) {
            try {
                const ace = await loadAce();
                if (removed) return;
                editor = ace.edit(dom);
                editor.session.setUseWorker(!attrs.text);
                editor.session.setMode(attrs.text ? 'ace/mode/text' : 'ace/mode/json');
                editor.setValue(attrs.value, -1);
                attrs.onready(editor);
            } catch (error) {
                if (!removed) attrs.onerror(error.message);
            }
            m.redraw();
        },
        onbeforeupdate: () => false,
        onremove() { removed = true; editor?.destroy(); },
        view: () => m('.editor-host.border.rounded'),
    };
}
