"""Read-only snapshot of the stats and lobby markers shown on the dashboard."""
from flask import Blueprint, jsonify

from ..utils import store


dashboard_api = Blueprint('dashboard', __name__)
PLAYER_FIELDS = store.DASHBOARD_FIELDS['player']
MENU_FIELDS = store.DASHBOARD_FIELDS['menu']
SNAPSHOT_FIELDS = tuple(('player', field) for field in PLAYER_FIELDS) + tuple(
    ('menu', field) for field in MENU_FIELDS
)


def balance(value):
    # Decimal strings keep large balances exact when read by JavaScript.
    if type(value) is int and value >= 0:
        return str(value)
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        return value
    return None


def marker(value):
    if isinstance(value, (str, int)):
        return bool(value) and value != '0'
    return None


def player_snapshot():
    try:
        values = store.read_hash_fields(SNAPSHOT_FIELDS)
    except store.StoreError:
        return {'error': 'dashboard_unavailable'}
    return dict(player={field: balance(values.get(('player', field))) for field in PLAYER_FIELDS},
                menu={field: marker(values.get(('menu', field))) for field in MENU_FIELDS})


@dashboard_api.get('/status')
def snapshot():
    data = player_snapshot()
    response = jsonify(data)
    if 'error' in data:
        response.status_code = 503
    response.headers['Cache-Control'] = 'no-store'
    return response
