"""GET/XML transport for the local Macro Recorder client."""
import codecs
import hashlib
import json
import logging
from pathlib import Path
import re
import sqlite3
from xml.etree import ElementTree as ET

from flask import Blueprint, Response, request

from .. import playback, result, settings
from ..utils import store
from ..playback import CallbackError


input_api = Blueprint('input_callbacks', __name__)
FILES = {'adventure_lvl_position.txt', 'event-great-storm-position.txt', 'soulstone-hero-ban.txt',
         'captured_image.png', 'onefile.txt', 'twofile.txt'}
SETS = {'hero', 'player', 'menu', 'status'}
OPERATIONS = {'action', 'out', 'complete', 'incr', 'day', 'stats', 'append', 'file'}
MAX_SLOT = 64 * 1024


class HideCallbackURLs(logging.Filter):
    def filter(self, record):
        return '/api/v1/input/' not in record.getMessage()


@input_api.record_once
def protect_access_log(state):
    logger = logging.getLogger('werkzeug')
    if not any(isinstance(f, HideCallbackURLs) for f in logger.filters):
        logger.addFilter(HideCallbackURLs())


def xml(root='callback', **fields):
    element = ET.Element(root)
    for name, value in fields.items():
        ET.SubElement(element, name).text = str(value)
    return ET.tostring(element, encoding='unicode').replace('\r', '&#13;')


def response(text, status=200):
    return Response(text, status=status, content_type='application/xml; charset=utf-8',
                    headers={'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer',
                             'X-Content-Type-Options': 'nosniff'})


def check(condition, code='invalid_params', status=400):
    if not condition:
        raise CallbackError(code, status)


def slot_text(directory, call, slot):
    check(re.fullmatch(r'[1-9]|1[0-6]', slot))
    path = directory / f'slot-{call}-{slot}.txt'
    check(path.resolve().parent == directory and path.is_file(), 'invalid_slot')
    with path.open('rb') as stream:
        raw = stream.read(MAX_SLOT + 1)
    check(len(raw) <= MAX_SLOT, 'slot_too_large', 413)
    try:
        encoding = 'utf-16' if raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)) else 'utf-8-sig'
        return raw.decode(encoding)
    except UnicodeError:
        raise CallbackError('invalid_slot_encoding') from None


def prepare(op, params, token, call):
    """Consume the entire named schema and validate all values before any effect."""
    p = params.copy()
    directory = settings.INPUT_HTTP_DIR.resolve() / token

    def name(key) -> str:
        s = p.pop(key, '')
        check(re.fullmatch(r'[a-zA-Z0-9_-]{1,80}', s))
        return s

    def value(key='value', slot='slot') -> str:
        if slot in p:
            return slot_text(directory, call, p.pop(slot))
        s = p.pop(key, None)
        check(s is not None and re.fullmatch(r'[A-Za-z0-9._~-]{0,256}', s))
        return s if s is not None else ''

    def number(s):
        check(s.isascii() and s.isdecimal() and len(s) <= 18)
        return int(s)

    def pairs():
        data = {}
        for i in range(1, 17):
            if f'k{i}' not in p:
                break
            field = p.pop(f'k{i}')
            if op == 'file':
                check(field in FILES)
                cache = Path(settings.APP_DATA_CACHE_DIR).resolve()
                check((cache / field).resolve().parent == cache)
            else:
                check(re.fullmatch(r'[a-zA-Z0-9_-]{1,80}', field))
            check(field not in data)
            s = value(f'v{i}', f's{i}')
            data[field] = number(s) if s.isnumeric() else s
        check(data)
        return data

    set_name = p.pop('set', 'status') if op in {'day', 'stats', 'append', 'incr', 'complete'} else None
    check(set_name is None or set_name in SETS)
    fields: dict = dict(ok=1, operation=op)
    if op == 'action':
        s = value()
        # Never echo arbitrary slot text containing XML 1.0 control characters.
        check(re.fullmatch(r'[\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]*', s))
        fields['value'] = number(s) if s.isnumeric() else s
        fn, args = result.action, (s,)
    elif op == 'out':
        check(name('name') == 'is_on_main_screen')
        fn, args = result.out, ('is_on_main_screen', value())
    elif op == 'incr':
        field = name('name')
        amount = p.pop('amount', '1')
        number(amount)
        fn, args = result.incr, (field, amount, set_name)
    elif op == 'complete':
        fn, args = result.complete, (name('name'), set_name)
    elif op == 'append':
        fn, args = result.append, (set_name, name('name'), value())
    elif op == 'file':
        fn, args = result.file_values, (pairs(),)
    elif op in {'day', 'stats'}:
        fn = result.day_values if op == 'day' else result.stats_values
        args = (set_name, pairs())
    else:
        raise CallbackError('unknown_operation', 404)
    check(not p)

    def execute():
        fn(*args)  # 0 may mean success (zero listeners or an overwritten field)
        return xml(**fields), fields.get('value')
    return execute


@input_api.route('/<operation>', methods=['GET', 'POST', 'OPTIONS'], provide_automatic_options=False)
def callback(operation):
    try:
        check(request.method == 'GET', 'get_required', 405)
        check(request.remote_addr == '127.0.0.1' and request.host.split(':')[0] == '127.0.0.1'
              and not request.headers.get('Origin') and not request.headers.get('X-Forwarded-For')
              and request.headers.get('Sec-Fetch-Site') in (None, 'none'), 'local_only', 403)
        check(len(request.query_string) <= 4096, 'query_too_long', 414)
        # Macro Recorder substitutes verbatim. Only URL-safe ASCII goes inline.
        check(re.fullmatch(rb'[a-zA-Z0-9._~=&-]*', request.query_string))
        check(all(len(v) == 1 for _, v in request.args.lists()))
        p = request.args.to_dict()
        if operation == 'session':
            check(not p)
            token = playback.claim()
            return response(xml('session', token=token, directory=settings.INPUT_HTTP_DIR.resolve() / token))
        check(operation in OPERATIONS, 'unknown_operation', 404)
        token, call = p.pop('run', ''), p.pop('call', '')
        check(re.fullmatch(r'[0-9a-f]{48}', token) and re.fullmatch(r'[A-Za-z0-9_-]{1,48}', call))
        signature = hashlib.sha256(json.dumps([operation, p], sort_keys=True).encode()).hexdigest()
        reply = playback.deliver(token, call, signature, lambda: prepare(operation, p, token, call),
                                 terminal=operation == 'action')
        return response(reply)
    except CallbackError as exc:
        return response(xml(ok=0, error=exc.code), exc.status)
    except (store.StoreError, OSError, sqlite3.Error, ValueError, TypeError):
        return response(xml(ok=0, error='delivery_uncertain'), 503)

