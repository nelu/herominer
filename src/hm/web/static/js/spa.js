import {m, socket, withIcon} from './spa-common.js';
import {Dashboard, Tasks} from './spa-monitor.js';
import {Heroes} from './spa-heroes.js';
import {Configuration} from './spa-configuration.js';

const pages = [['/', 'Dashboard', 'speedometer2'], ['/heroes/', 'Heroes', 'person-badge'],
    ['/tasks/', 'Tasks', 'list-check'], ['/configuration/', 'Configurations', 'gear']];

function Logs() {
    let connected = socket.connected, frame, follow = true, output;
    let lines = [];
    const append = ({message}) => {
        if (typeof message !== 'string') return;
        lines.push(message);
        if (lines.length > 500) lines.shift();
        if (!frame) frame = requestAnimationFrame(() => { frame = null; m.redraw(); });
    };
    const connection = () => { connected = socket.connected; m.redraw(); };
    const scroll = () => { if (follow && output) output.scrollTop = output.scrollHeight; };
    return {
        oninit() {
            socket.on('log', append).on('connect', connection).on('disconnect', connection).on('connect_error', connection);
        },
        onremove() {
            socket.off('log', append).off('connect', connection).off('disconnect', connection).off('connect_error', connection);
            cancelAnimationFrame(frame);
        },
        view: () => m('details.card.mb-4', {open: true, ontoggle: scroll}, [
            m('summary.card-header', [withIcon('terminal', 'Realtime Logs'), m('small.text-muted.ms-2', connected ? 'Live' : 'Disconnected')]),
            m('pre.log-output.bg-dark.text-light.p-3.m-0', {
                oncreate: ({dom}) => { output = dom; scroll(); }, onupdate: scroll,
                onscroll: ({target}) => { follow = target.scrollHeight - target.clientHeight - target.scrollTop < 24; },
            }, lines.length ? lines.join('\n') : 'Waiting for logs…'),
        ]),
    };
}

function Layout() {
    let activePath;
    function updatePage({attrs: {path}}) {
        if (path === activePath) return;
        if (activePath !== undefined) window.scrollTo(0, 0);
        activePath = path;
        document.title = `${pages.find(([url]) => url === path)[1]} · Hero Miner`;
    }
    return {
        oncreate: updatePage,
        onupdate: updatePage,
        view({attrs: {path}, children}) {
            return [
                m('h1', withIcon('shield-fill', 'Hero Miner Management')),
                m('nav.nav.nav-tabs.main-nav.mb-4', {'aria-label': 'Main navigation'}, pages.map(([url, name, glyph]) =>
                    m(m.route.Link, {href: url, class: `nav-link${path === url ? ' active' : ''}`,
                        'aria-current': path === url ? 'page' : undefined}, withIcon(glyph, name)))),
                m(Logs),
                m('main', children),
            ];
        },
    };
}

function page(path, component, extra = {}) {
    return {render: ({attrs}) => m(Layout, {path}, m(component, {...attrs, ...extra}))};
}

m.route.prefix = '';
m.route(document.getElementById('app'), '/', {
    '/': page('/', Dashboard),
    '/heroes/': page('/heroes/', Heroes),
    '/heroes/edit/:slug': page('/heroes/', Heroes, {mode: 'edit'}),
    '/heroes/create': page('/heroes/', Heroes, {mode: 'create'}),
    '/tasks/': page('/tasks/', Tasks),
    '/configuration/': page('/configuration/', Configuration),
});
