from flask import Blueprint, request, jsonify, render_template

from ... import jobs
from ...utils.session import status

task_api = Blueprint('tasks', 'hm.web.tasks')


def _task_entry(spec, next_run, task_status):
    return {
        "id": spec.name,
        "name": spec.name,
        "interval": f'{spec.interval_seconds} s' if spec.interval_seconds else None,
        "function": str(spec.function),
        "args": list(spec.args),
        "interval_seconds": spec.interval_seconds,
        "next_run": next_run.strftime('%Y-%m-%d %H:%M:%S') if next_run else None,
        "task_start": task_status.get("task_start"),
        "task_finish": task_status.get("task_finish"),
        "task_nextrun": task_status.get("task_nextrun"),
        "task_result": task_status.get("task_result"),
        "before": spec.before,
        "after": spec.after,
        "source": spec.source,
        "type": 'once' if spec.once else 'persistent',
    }


def _configured_specs(task_id=None):
    from ...tasks.catalog import spec_from_config
    from ...tasks.helper import get_configured_tasks

    specs = []
    for name, config in get_configured_tasks().items():
        if task_id is not None and name != task_id:
            continue
        spec = spec_from_config(name, config)
        if spec is not None:
            specs.append(spec)
    return specs


def task_snapshot(task_id=None):
    runner = jobs.get_runner()
    if runner is not None:
        active = runner.catalog_snapshot(task_id)
    else:
        active = [(spec, None) for spec in _configured_specs(task_id)]
    if not active:
        return {}
    history = status('tasks')
    statuses = history.get_all() if task_id is None else {task_id: history.get(task_id)}
    return {spec.name: _task_entry(spec, next_run, statuses.get(spec.name) or {})
            for spec, next_run in active}


@task_api.route("/", methods=["GET"])
def list_tasks():
    if request.headers.get('Accept') != 'application/json':
        return render_template('base.html')

    return jsonify(task_snapshot())


@task_api.route("/", methods=["POST", "PUT", "PATCH", "DELETE"])
def task_writes_disabled():
    return jsonify({
        "error": "Tasks are defined by configuration files. Edit them through /configuration/."
    }), 405


@task_api.route("/<path:task_id>", methods=["GET"])
def task_details(task_id):
    task = task_snapshot(task_id).get(task_id)
    if task is None:
        return jsonify({"error": "Task not found"}), 404
    return jsonify(task)


@task_api.route("/<path:task_id>", methods=["PUT", "PATCH", "DELETE"])
def task_write_disabled(task_id):
    return jsonify({
        "error": "Tasks are defined by configuration files. Edit them through /configuration/."
    }), 405
