"""Assemble the packaged scripts locally; no include URLs or page globals."""
from functools import cache
from importlib.resources import files

from ..utils.log import logger

log = logger(__name__)

DEFAULT_COLLECTOR = {
    'navigation_timeout_ms': 30000,
    'post_selector': "div[data-ad-preview*='message']",
    'link_selector': 'a[href]',
    'link_hosts': ['bit.ly', 'herowars.me'],
    'link_protocols': ['http:', 'https:'],
    'cookie_prefix': 'vbl_',
    'cookie_days': 7,
    'scroll': {
        'step_ratio': 0.85,
        'settle_ms': 1200,
        'idle_rounds': 3,
        'max_steps': 20,
        'max_distance_px': 30000,
        'deadline_ms': 120000,
    },
}


def _merge_options(conf):
    """Deep-merge a social.json collector block over the packaged defaults."""
    conf = conf or {}
    options = {key: value for key, value in DEFAULT_COLLECTOR.items() if key != 'scroll'}
    options.update({key: value for key, value in conf.items() if key != 'scroll'})
    scroll = dict(DEFAULT_COLLECTOR['scroll'])
    scroll.update(conf.get('scroll') or {})
    options['scroll'] = scroll
    return options


@cache
def collector_bundle():
    assets = files('hm').joinpath('web', 'static', 'js')
    jquery = assets.joinpath('jquery.min.js').read_text(encoding='utf-8')
    collector = assets.joinpath('collect-bonus-links.js').read_text(encoding='utf-8')
    # Select jQuery's private CommonJS export, even on pages with an AMD loader.
    return ('const done = arguments[arguments.length - 1];\n'
            'const options = arguments.length > 1 ? arguments[0] : {};\n'
            'const module = {exports: {}}, define = undefined;\n' + jquery + '\n;\n' + collector)


def collect_bonus_links(session, stop, url=None, config=None):
    options = _merge_options(config)
    browser = session.browser()
    if url is not None:
        browser.set_page_load_timeout(options['navigation_timeout_ms'] / 1000)
        browser.get(url)
    browser.set_script_timeout(options['scroll']['deadline_ms'] / 1000 + 20)
    reply = browser.execute_async_script(collector_bundle(), options)
    if 'error' in reply:
        raise RuntimeError(reply['error'])
    links = reply.get('links') or []
    log.info('collect_bonus_links: %s new links, diagnostics=%s',
             len(links), reply.get('diagnostics'))
    return links
