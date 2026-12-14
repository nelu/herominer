let tasks = {};
let sort = null;

function showTaskDetails(name, open = true) {
    const task = tasks[name];
    const modal = $('#taskDetailModal');
    if (!Object.hasOwn(tasks, name)) {
        modal.modal('hide');
        return;
    }
    const panel = document.getElementById('task-details-template').content.cloneNode(true);
    const fields = {
        id: task.id, name: task.name, interval: task.interval, source: task.source,
        start: task.task_start, finish: task.task_finish, 'next-run': task.next_run,
        'next-scheduled': task.task_nextrun, result: JSON.stringify(task.task_result, null, 2),
        after: task.after, before: task.before, type: task.type, args: JSON.stringify(task.args),
    };
    for (const [key, value] of Object.entries(fields)) {
        panel.querySelector(`#task-${key}`).textContent = value ?? '—';
    }
    $('#taskDetailTitle').text(`Task Details: ${name}`);
    $('#taskDetailBody').empty().append(panel);
    modal.data('task-id', name);
    if (open) modal.modal('show');
}

function createTaskRow(task) {
    const row = document.getElementById('task-row-template').content.cloneNode(true).querySelector('tr');
    const fields = {
        name: task.name, interval: task.interval, 'next-run': task.next_run || 'Not scheduled',
        'last-run': task.task_start || 'Never', result: task.task_result === true ? 'Success'
            : task.task_result === false ? 'Failed' : task.task_result ?? '—',
        start: task.after, before: task.before, source: task.source, args: JSON.stringify(task.args),
    };
    for (const [key, value] of Object.entries(fields)) {
        row.querySelector(`.task-${key}`).textContent = value ?? '—';
    }
    const state = task.task_result === false ? 'danger'
        : task.task_start && !task.task_finish ? 'success'
        : task.type === 'once' ? 'warning' : 'info';
    row.querySelector('.status-indicator').classList.add(`status-${state}`);
    row.querySelector('.view-btn').addEventListener('click', () => showTaskDetails(task.id));
    return row;
}

function renderTasks(snapshot = tasks) {
    const body = $('#taskTableBody');
    const search = $('#taskSearchInput').val().toLowerCase();
    tasks = snapshot;
    body.find('.view-btn').each((_, el) => bootstrap.Tooltip.getInstance(el)?.dispose());
    body.empty();
    const rows = Object.values(tasks).map(createTaskRow);
    const visible = rows.filter(row => row.textContent.toLowerCase().includes(search));
    if (sort) {
        const {index, direction} = sort;
        visible.sort((a, b) => direction * a.cells[index].textContent.localeCompare(
            b.cells[index].textContent, undefined, {numeric: true}
        ));
    }
    if (visible.length) {
        body.append(visible);
        body.find('.view-btn').each((_, el) => bootstrap.Tooltip.getOrCreateInstance(el));
    } else {
        const message = rows.length ? 'No tasks match your search' : 'No tasks found';
        body.append($('<tr>').append($('<td>', {colspan: 11, class: 'text-center', text: message})));
    }
    const modal = $('#taskDetailModal');
    if (modal.hasClass('show')) showTaskDetails(modal.data('task-id'), false);
}

$(document).ready(() => {
    $('#taskSearchInput').on('input', () => renderTasks());
    $('#clearSearchBtn').on('click', () => {
        $('#taskSearchInput').val('');
        renderTasks();
    });
    $('.sortable').on('click', function () {
        const index = this.cellIndex;
        sort = {index, direction: sort?.index === index ? -sort.direction : 1};
        $('.sortable').removeClass('sort-asc sort-desc');
        $(this).addClass(sort.direction === 1 ? 'sort-asc' : 'sort-desc');
        renderTasks();
    });
});
