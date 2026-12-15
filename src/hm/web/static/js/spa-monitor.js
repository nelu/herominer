import {m, socket, subscribe, errorMessage, searchBox, sortedRows, sortableHeading, tableCard,
    statusDot, withIcon, Modal} from './spa-common.js';

const driverNames = [['chromium', 'Chromium'], ['macro-recorder', 'Macro Recorder']];
const stateLabels = {running: 'Running', stopped: 'Stopped', unmanaged: 'Running · unmanaged',
    starting: 'Starting…', stopping: 'Stopping…', unknown: 'Unknown'};

function balance(value) {
    return value == null ? '—' : new Intl.NumberFormat().format(BigInt(value));
}

function duration(seconds) {
    if (seconds == null) return '—';
    const days = Math.floor(seconds / 86400), hours = Math.floor(seconds / 3600) % 24;
    const minutes = Math.floor(seconds / 60) % 60;
    return [days && `${days}d`, (days || hours) && `${hours}h`, (days || hours || minutes) && `${minutes}m`,
        `${seconds % 60}s`].filter(Boolean).join(' ');
}

function detailRow([label, value, title]) {
    return m('.d-flex.justify-content-between.gap-3.border-top.py-2', [
        m('dt.fw-normal.flex-shrink-0', label),
        m('dd.fw-normal.text-end.text-break.mb-0', {title}, value ?? '—'),
    ]);
}

function dashboardCard(icon, title, body, status) {
    return m('.col', m('section.card.h-100', [m('h3.h5.card-header', withIcon(icon, title)),
        m('.card-body', body), m('.card-footer.text-muted', {role: 'status'}, status),
    ]));
}

const gib = new Intl.NumberFormat(undefined, {maximumFractionDigits: 1});

function driverDetails(key, status) {
    const {pid, started, tabs, url, macro, state, cpu, memory} = status;
    if (state !== 'running' && state !== 'unmanaged') return null;
    const uptime = started == null ? null : Math.max(0, Math.floor(Date.now() / 1000 - started));
    const fields = [['PID', pid], ['Uptime', duration(uptime)]];
    if (state === 'running') {
        if (key === 'chromium') fields.push(['Open tabs', tabs], ['URL', url, url]);
        else if (macro) fields.push(['Script', macro]);
    }
    const ram = memory == null ? null : memory >= 2 ** 30
        ? `${gib.format(memory / 2 ** 30)} GiB` : `${gib.format(memory / 2 ** 20)} MiB`;
    fields.push(['CPU', cpu == null ? null : `${cpu}%`], ['Memory', ram]);

    return m('dl.small.mt-2.mb-0', fields.map(detailRow));
}

function clockText(time, timezone) {
    return time && `${time.slice(0, 19).replace('T', ' ')} · ${timezone ? `${timezone} · ` : ''}UTC${time.slice(19)}`;
}

function applicationDetails(status) {
    const {resources, directory, data_directory, app_time, app_timezone, app_timezone_configured} = status || {};
    const appClock = clockText(app_time, app_timezone);
    const {memory, cpu} = resources || {};
    const usage = [memory != null && `RAM ${Math.round(memory / 2 ** 20)}MB`,
        cpu != null && `CPU ${cpu}%`].filter(Boolean).join(' · ');
    return m('dl.mb-0', [
        ['Resources', usage || null],
        ['App directory', directory, directory],
        ['Data directory', data_directory, data_directory],
        ['Application time '+ (app_timezone_configured ? '' : ' (system default)'), appClock && `${appClock}`],

    ].map(detailRow));
}

function systemDetails(status) {
    const {time, timezone, app_time, app_timezone, app_timezone_configured,
        cpu, cpu_count, memory, memory_total, disk, gpu, uptime} = status || {};
    const cpuDetails = [cpu != null && `${cpu}%`, cpu_count != null && `${cpu_count} logical cores`].filter(Boolean).join(' · ');
    const ramTotal = memory_total == null ? '' : `${gib.format(memory_total / 2 ** 30)}GB / `;
    return m('dl.mb-0', [
        ['System time', clockText(time, timezone)],
        ['CPU', cpuDetails || null],
        ['Memory', memory == null ? null : `${ramTotal}${memory}% used`],
        ['Disk', disk && `${disk.percent}% · ${gib.format(disk.used / 2 ** 30)} / ${gib.format(disk.total / 2 ** 30)} GiB`],
        ['GPU', gpu ? gpu.map(({name, percent, used_mib, total_mib}) => m('div', [name,
            percent != null && ` · ${percent}%`,
            used_mib != null && total_mib != null && ` · ${used_mib} / ${total_mib} MiB VRAM`,
        ])) : status ? 'Unavailable' : null],
        ['System uptime', duration(uptime)],
    ].map(detailRow));
}

export function Dashboard() {
    let dispose, mounted = false, live = false, playerStatus, updated, systemStatus, drivers = {};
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
                system_status: data => systemStatus = data,
            }, connected => { live = connected; if (!connected) drivers = {}; });
        },
        onremove() { mounted = false; dispose(); },
        view() {
            const {player = {}, menu = {}, error} = playerStatus || {};
            return m('section', [
                m('h2', 'Dashboard'),
                m('.row.row-cols-1.row-cols-lg-2.g-4', [
                    dashboardCard('person-badge', 'Player Overview', [
                        m('dl.row', [['Gold', 'gold', 'coin'], ['Energy', 'energy', 'lightning-charge']].map(([label, key, glyph]) =>
                            m('.col-6', [m('dt', withIcon(glyph, label)), m('dd.fs-4.fw-normal', balance(player[key]))]))),
                        m('dl.mb-0', [['Mail', 'mail', 'envelope'], ['Special Events', 'special-events', 'calendar-event'],
                            ['Season Events', 'season-events', 'calendar-event']]
                            .map(([label, key, glyph]) => m('.d-flex.justify-content-between.border-top.py-2', [m('dt.fw-normal', withIcon(glyph, label)),
                                m('dd.badge.mb-0', {class: menu[key] === true ? 'bg-warning text-dark' : 'bg-secondary'},
                                    menu[key] === true ? 'Flagged' : menu[key] === false ? 'Not flagged' : 'Unknown')]))),
                    ], !live ? 'Disconnected · player values may be out of date' : error ? 'Player status is unavailable.' :
                        updated ? `Last update: ${updated.toLocaleTimeString()}` : 'Loading player status…'),
                    dashboardCard('cpu', 'Application', [...driverNames.map(([key, label]) => {
                        const status = drivers[key] || {};
                        const {state = 'unknown', error: driverError, busy} = status;
                        return m('.py-2', [m('.d-flex.flex-wrap.align-items-center.gap-2', {'data-driver': key}, [m('strong', label),
                            m('span.badge', {class: state === 'running' ? 'bg-success' : 'bg-secondary'}, stateLabels[state]),
                            state === 'running' && typeof busy === 'boolean' &&
                                m('span.badge', {class: busy ? 'bg-warning text-dark' : 'bg-secondary'}, busy ? 'Busy' : 'Idle'),
                            m('button.btn.btn-sm.btn-outline-success.ms-auto', {'aria-label': `Start ${label}`,
                                disabled: !live || pending.has(key) || state !== 'stopped', onclick: () => command(key, 'start')}, 'Start'),
                            m('button.btn.btn-sm.btn-outline-danger', {'aria-label': `Stop ${label}`,
                                disabled: !live || pending.has(key) || state !== 'running', onclick: () => command(key, 'kill')}, 'Stop'),
                        ]), driverDetails(key, status), errorMessage(errors[key] || driverError)]);
                    }), applicationDetails(systemStatus)], live ? 'Connected · status updates automatically' : 'Disconnected · reconnecting…'),
                    dashboardCard('pc-display', 'System', systemDetails(systemStatus),
                        !live ? 'Disconnected · system values may be out of date' :
                            systemStatus ? 'Connected · status updates automatically' : 'Loading system status…'),
                ]),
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
