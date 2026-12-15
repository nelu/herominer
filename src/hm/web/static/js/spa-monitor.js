import {m, socket, subscribe, errorMessage, searchBox, sortedRows, sortableHeading, tableCard,
    statusDot, withIcon, Modal} from './spa-common.js';

const driverNames = [['chromium', 'Chromium'], ['macro-recorder', 'Macro Recorder']];
const stateLabels = {running: 'Running', stopped: 'Stopped', unmanaged: 'Running · unmanaged',
    starting: 'Starting…', stopping: 'Stopping…', unknown: 'Unknown'};

function balance(value) {
    return value == null ? '—' : new Intl.NumberFormat().format(BigInt(value));
}

export function Dashboard() {
    let dispose, mounted = false, live = false, playerStatus, updated, drivers = {};
    const pending = new Set(), errors = {};
    function command(key, action) {
        if (action === 'kill' && !confirm(`Stop ${driverNames.find(([id]) => id === key)[1]}?`)) return;
        pending.add(key);
        delete errors[key];
        socket.timeout(5000).emit('driver_command', {driver: key, action}, (error, reply) => {
            if (!mounted) return;
            pending.delete(key);
            if (error || !reply?.ok) errors[key] = reply?.error || 'Command acknowledgement unavailable.';
            m.redraw();
        });
    }
    return {
        oninit() {
            mounted = true;
            dispose = subscribe('dashboard', {
                dashboard_status: data => { playerStatus = data; updated = new Date(); },
                driver_status: data => drivers = data,
            }, connected => { live = connected; if (!connected) drivers = {}; });
        },
        onremove() { mounted = false; dispose(); },
        view() {
            const {player = {}, menu = {}, error} = playerStatus || {};
            return m('section', [
                m('h2', 'Dashboard'),
                m('section.card.mb-4', [m('h3.h5.card-header', withIcon('person-badge', 'Player Overview')), m('.card-body', [
                    m('dl.row', [['Gold', 'gold', 'coin'], ['Energy', 'energy', 'lightning-charge']].map(([label, key, glyph]) =>
                        m('.col-6', [m('dt', withIcon(glyph, label)), m('dd.fs-4', balance(player[key]))]))),
                    m('dl.mb-0', [['Mail', 'mail', 'envelope'], ['Special Events', 'special-events', 'calendar-event'],
                        ['Season Events', 'season-events', 'calendar-event']]
                        .map(([label, key, glyph]) => m('.d-flex.justify-content-between.border-top.py-2', [m('dt', withIcon(glyph, label)),
                            m('dd.badge.mb-0', {class: menu[key] === true ? 'bg-warning text-dark' : 'bg-secondary'},
                                menu[key] === true ? 'Flagged' : menu[key] === false ? 'Not flagged' : 'Unknown')]))),
                ]), m('.card-footer.text-muted', {role: 'status'}, !live ? 'Disconnected · player values may be out of date' :
                    error ? 'Player status is unavailable.' : updated ? `Last update: ${updated.toLocaleTimeString()}` : 'Loading player status…')]),
                m('section.card', [m('h3.h5.card-header', withIcon('cpu', 'Driver')), m('.card-body', driverNames.map(([key, label]) => {
                    const {state = 'unknown', error: driverError} = drivers[key] || {};
                    return m('.py-2', [m('.d-flex.align-items-center.gap-2', {'data-driver': key}, [m('strong', label),
                        m('span.badge', {class: state === 'running' ? 'bg-success' : 'bg-secondary'}, stateLabels[state]),
                        m('button.btn.btn-sm.btn-outline-success.ms-auto', {'aria-label': `Start ${label}`,
                            disabled: !live || pending.has(key) || state !== 'stopped', onclick: () => command(key, 'start')}, 'Start'),
                        m('button.btn.btn-sm.btn-outline-danger', {'aria-label': `Stop ${label}`,
                            disabled: !live || pending.has(key) || state !== 'running', onclick: () => command(key, 'kill')}, 'Stop'),
                    ]), errorMessage(errors[key] || driverError)]);
                })), m('.card-footer.text-muted', {role: 'status'}, live ? 'Connected · status updates automatically' : 'Disconnected · reconnecting…')]),
            ]);
        },
    };
}

const taskColumns = [['name', 'Name'], ['interval', 'Interval'], ['next_run', 'Next Run'],
    ['task_start', 'Last Run'], ['task_result', 'Result'], ['after', 'After'], ['before', 'Before'],
    ['source', 'Source'], ['args', 'Args']];
const extraDetails = [['function', 'Function'], ['type', 'Type'], ['task_finish', 'Finish'], ['task_nextrun', 'Next Scheduled']];

function taskValue(task, field) {
    const value = task[field];
    if (field === 'task_result' && typeof value === 'boolean') return value ? 'Success' : 'Failed';
    return value == null ? '—' : typeof value === 'object' ? JSON.stringify(value) : String(value);
}

function taskResult(task) {
    const running = task.task_start && !task.task_finish;
    const color = running ? 'primary' : task.task_result === false ? 'danger'
        : task.task_result === true ? 'success' : task.type === 'once' ? 'warning' : 'info';
    return [statusDot(color), running ? [m('span.visually-hidden', 'Running. '), taskValue(task, 'task_result')]
        : [task.type === 'once' && m('span.visually-hidden', 'One-time task. '), taskValue(task, 'task_result')]];
}

export function Tasks() {
    let snapshot, dispose, query = '', sort, selected, status = 'Connecting…';
    return {
        oninit() {
            dispose = subscribe('tasks', {tasks_snapshot: data => {
                snapshot = data;
                if (selected && !Object.hasOwn(data, selected)) selected = null;
                status = 'Live';
            }}, connected => status = connected ? 'Waiting for tasks…' : 'Disconnected · reconnecting…');
        },
        onremove() { dispose(); },
        view() {
            const rows = sortedRows(Object.values(snapshot || {}).filter(task =>
                taskColumns.some(([field]) => taskValue(task, field).toLowerCase().includes(query.toLowerCase()))), sort);
            return m('section', [
                m('h2', 'Scheduled Tasks'),
                m('p', ['Monitor the jobs defined in ', m(m.route.Link, {href: '/configuration/?tab=files'}, 'Configuration Files'), '.']),
                m('p.text-muted', {role: 'status'}, status),
                tableCard('Task Overview', m('.col-12.col-sm-6', searchBox('Search tasks…', query, value => query = value)),
                    m('table.table.table-striped.table-hover.align-middle.mb-0', [
                    m('thead', m('tr', [taskColumns.map(col => sortableHeading(col, sort, value => sort = value)), m('th', 'Actions')])),
                    m('tbody', rows.length ? rows.map(task => m('tr', {key: task.id}, [
                        taskColumns.map(([field]) => m('td', field === 'task_result' ? taskResult(task) : taskValue(task, field))),
                        m('td', m('button.btn.btn-sm.btn-outline-primary.text-nowrap', {onclick: () => selected = task.id}, withIcon('eye', 'Details'))),
                    ])) : m('tr', m('td.text-muted', {colspan: 10}, snapshot ? 'No matching tasks' : 'Loading tasks…'))),
                ])),
                selected && m(Modal, {title: `Task Details: ${selected}`, onclose: () => selected = null},
                    m('dl.row', [...taskColumns, ...extraDetails].map(([field, label]) => [
                        m('dt.col-sm-4', label), m('dd.col-sm-8.text-break', taskValue(snapshot[selected], field)),
                    ]))),
            ]);
        },
    };
}
