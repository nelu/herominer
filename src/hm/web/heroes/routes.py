from flask import Blueprint, request, jsonify, render_template
import re

from ...game.heroes.hero.hero import Hero
from ...game.heroes.hero_data import HeroData

hero_api = Blueprint('heroes', 'hm.web.heroes')

@hero_api.route("/", methods=["GET"])
def list_heroes():
    if request.headers.get('Accept') == 'application/json':
        # API request - return JSON
        hdata = HeroData()
        # A browser visit must not start game automation to refresh missing stats.
        return jsonify({slug: Hero(slug, data, cached_only=True).to_dict()
                        for slug in hdata.list_heroes() if (data := hdata.get_hero(slug))})
    else:
        # Browser request - return HTML
        return render_template('base.html')

@hero_api.route("/", methods=["POST"])
def create_hero():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return {'error': 'Hero data must be a JSON object'}, 400
    name = data.get('name')
    if not isinstance(name, str) or not name.strip() or type(data.get('id')) is not int or data['id'] <= 0:
        return {'error': 'A hero name and a positive integer game ID are required'}, 400
    slug = re.sub(r'[^a-z0-9]+', '-', name.lower()).strip('-')
    if not slug:
        return {'error': 'The hero name must contain a letter or digit'}, 400
    data.setdefault('short_name', slug)
    hdata = HeroData()
    if hdata.get_hero(slug) is not None or not hdata.add_hero(slug, data):
        return {'error': 'A hero with this name already exists'}, 409
    return jsonify({'id': slug, 'data': data}), 201

@hero_api.route('/create')
@hero_api.route("/edit/<slug>")
def hero_editor(slug=None):
    return render_template('base.html')

@hero_api.route("/<hero_id>", methods=["GET", "PUT", "PATCH", "DELETE"])
def hero_ops(hero_id):
    hdata = HeroData()
    if request.method == 'DELETE':
        return {'message': 'Deleted'} if hdata.delete_hero(hero_id) else ({'error': 'Not found'}, 404)
    current = hdata.get_hero(hero_id)
    if not current:
        return {'error': 'Not found'}, 404
    if request.method == "GET":
        return jsonify(Hero(hero_id, current, cached_only=True).to_dict())
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return {'error': 'Hero data must be a JSON object'}, 400
    if data and not hdata.update_hero(hero_id, data):
        return {'error': 'Not found'}, 404
    return {'id': hero_id, 'data': {**current, **data}}
