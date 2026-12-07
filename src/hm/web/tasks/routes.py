from datetime import datetime
import uuid

from flask import request, jsonify, render_template
from pytimeparse import parse

from . import task_api
from ...tasks.helper import get_configured_tasks, remove_task, schedule_task
from ...utils import store
from ...utils.session import status


def _next_run(task_name):
    schedule = store.get_task_schedule(task_name) or {}
    next_run = schedule.get("next_run")
    return datetime.fromtimestamp(next_run).strftime('%Y-%m-%d %H:%M:%S') if next_run else None


def _task_entry(task_name, task, task_status, task_type):
    return {
        "id": task_name,
        "name": task_name,
        "interval": task.get("interval"),
        "function": str(task.get("function")),
        "args": task.get("args", []),
        "interval_seconds": parse(task["interval"]) if task.get("interval") else None,
        "next_run": _next_run(task_name),
        "task_start": task_status.get("task_start"),
        "task_finish": task_status.get("task_finish"),
        "task_nextrun": task_status.get("task_nextrun"),
        "task_result": task_status.get("task_result"),
        "before": task.get("before"),
        "after": task.get("after"),
        "type": task_type,
    }


@task_api.route("/", methods=["GET"])
def list_tasks():
    if request.headers.get('Accept') != 'application/json':
        return render_template("list_tasks.html")

    config_tasks = get_configured_tasks()
    task_statuses = status('tasks').get_all()
    combined = {}

    for task_name, task in config_tasks.items():
        task_status = task_statuses.get(task_name, {})
        task_type = "once" if task_status.get("once") else "persistent"
        combined[task_name] = _task_entry(task_name, task, task_status, task_type)

    for task_name, task_status in task_statuses.items():
        if task_name not in combined:
            combined[task_name] = _task_entry(task_name, {}, task_status, "once")

    return jsonify(combined)


@task_api.route("/", methods=["POST"])
def create_task():
    data = request.json or {}
    task_id = str(uuid.uuid4())

    task_name = data.get("name") or f"task_{task_id}"
    function_name = data.get("function")
    once = data.get("once", True)
    interval = data.get("interval", once and "1 second" or None)

    if not function_name or not interval or parse(interval) is None:
        return jsonify({"error": "Function name and a valid interval are required"}), 400

    try:
        schedule_task(task_name, {
            "function": function_name,
            "interval": interval,
            "args": data.get("args", []),
            "once": once,
        })
        return jsonify({"id": task_name, "data": data}), 201
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@task_api.route("/<task_id>", methods=["GET", "PUT", "PATCH", "DELETE"])
def task_ops(task_id):
    config_task = get_configured_tasks().get(task_id)
    task_status = status('tasks').get(task_id)

    if not config_task and not task_status:
        return jsonify({"error": "Task not found"}), 404

    if request.method == "GET":
        task = config_task or {}
        return jsonify(_task_entry(task_id, task, task_status or {},
                                  "once" if (task_status or {}).get("once") else "persistent"))

    if request.method in ("PUT", "PATCH"):
        data = request.json or {}
        task = dict(config_task or {})
        task.update({
            "function": data.get("function", task.get("function", task_status and task_status.get("function"))),
            "interval": data.get("interval", task.get("interval")),
            "args": data.get("args", task.get("args", [])),
            "once": data.get("once", task.get("once", False)),
        })

        if not task.get("function") or not task.get("interval"):
            return jsonify({"error": "Function name and interval are required"}), 400

        schedule_task(task_id, task)
        return jsonify({"message": "Task updated", "id": task_id})

    remove_task(task_id)
    status('tasks').remove(task_id)
    return jsonify({"message": "Task deleted", "id": task_id})
