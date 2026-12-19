from flask import Blueprint, request, jsonify, render_template

from ...config.runtime import (ConfigRestartRequired, ConfigUnknownOption,
                               config_manager)
from ...driver.config import (ConfigNameError, JSONConfig, config_file,
                              config_names, resolve_config_name)
from ...tasks.catalog import validate_config
from ...utils.log import logger

config_api = Blueprint('configuration', 'hm.web.configuration')
log = logger(__name__)

def _target(raw):
    if not isinstance(raw, str) or not raw.strip():
        raise ConfigNameError('A configuration name is required')
    return config_file(resolve_config_name(raw))


def _reject_name(exc):
    return jsonify({'error': str(exc)}), 400


@config_api.route('/', methods=['GET'])
def list_configs():
    if 'application/json' in request.headers.get('Accept', ''):
        configs = {}
        for name in config_names():
            try:
                configs[name] = dict(JSONConfig(name))
            except (ConfigNameError, OSError):
                continue
        return jsonify(configs)
    return render_template('base.html')


@config_api.route('/', methods=['POST'])
def create_config():
    data = request.get_json(silent=True) or {}
    try:
        path = _target(data.get('name'))
    except ConfigNameError as exc:
        return _reject_name(exc)

    if path.suffix.lower() != '.json':
        return jsonify({'error': 'Only JSON configurations can be created'}), 400
    content = data.get('content', {})
    if not isinstance(content, dict):
        return jsonify({'error': 'Configuration content must be a JSON object'}), 400
    try:
        validate_config(path.name, content)
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400
    if path.exists():
        return jsonify({'error': f"Configuration '{path.name}' already exists"}), 409

    try:
        cfg = JSONConfig(path.name)
        cfg.clear()
        cfg.update(content)
        cfg.save()
        return jsonify({'message': f"Created config '{path.name}'", 'data': dict(cfg)}), 201
    except Exception as exc:
        return jsonify({'error': str(exc)}), 500


@config_api.route('/runtime', methods=['GET'])
def get_runtime_config():
    return jsonify(config_manager.describe()), 200, {'Cache-Control': 'no-store'}


@config_api.route('/runtime', methods=['PUT'])
def update_runtime_config():
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict) or 'value' not in data:
        return jsonify({'error': 'Missing value'}), 400
    name = data.get('name')
    if not name:
        return jsonify({'error': 'Missing configuration name'}), 400

    try:
        result = config_manager.update(data.get('group'), name, data.get('value'), source='web')
    except ConfigRestartRequired as exc:
        return jsonify({'error': 'restart_required', 'scope': exc.scope,
                        'message': str(exc)}), 409
    except ConfigUnknownOption as exc:
        return jsonify({'error': str(exc)}), 400
    except (TypeError, ValueError) as exc:
        return jsonify({'error': str(exc)}), 400
    change = result['changes'][0]
    log.info('Runtime configuration updated: %s.%s (revision %s)',
             change['group'], change['name'], result['revision'])
    return jsonify(result)


@config_api.route('/<path:name>', methods=['GET'])
def get_config(name):
    try:
        path = _target(name)
    except ConfigNameError as exc:
        return _reject_name(exc)
    return jsonify(dict(JSONConfig(path.name)))


@config_api.route('/<path:name>', methods=['PUT'])
def update_config(name):
    try:
        path = _target(name)
    except ConfigNameError as exc:
        return _reject_name(exc)

    if path.suffix.lower() != '.json':
        return _update_text_config(path)

    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({'error': 'Configuration content must be a JSON object'}), 400
    try:
        validate_config(path.name, data)
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400

    try:
        cfg = JSONConfig(path.name)
        cfg.clear()
        cfg.update(data)
        cfg.save()
        return jsonify({'message': f'{path.name} updated', 'data': dict(cfg)})
    except Exception as exc:
        return jsonify({'error': str(exc)}), 500


def _update_text_config(path):
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        data = {'content': request.get_data(as_text=True)}
    if data.get('format', 'text') != 'text':
        return jsonify({'error': 'Only text format is supported for this file'}), 400
    text = data.get('content')
    if not isinstance(text, str):
        return jsonify({'error': 'Text content must be a string'}), 400

    try:
        cfg = JSONConfig(path.name)
        cfg.clear()
        cfg.update({'content': text})
        cfg.save()
        return jsonify({'message': f'{path.name} updated', 'data': dict(cfg)})
    except Exception as exc:
        return jsonify({'error': str(exc)}), 500


@config_api.route('/<path:name>', methods=['DELETE'])
def delete_config(name):
    try:
        path = _target(name)
    except ConfigNameError as exc:
        return _reject_name(exc)
    try:
        JSONConfig(path.name).reset()
        return jsonify({'message': f'{path.name} cleared'})
    except Exception as exc:
        return jsonify({'error': str(exc)}), 500
