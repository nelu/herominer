"""Assemble the packaged scripts locally; no include URLs or page globals."""
from functools import cache
from importlib.resources import files


@cache
def collector_bundle():
    assets = files('hm').joinpath('web', 'static', 'js')
    jquery = assets.joinpath('jquery.min.js').read_text(encoding='utf-8')
    collector = assets.joinpath('collect-bonus-links.js').read_text(encoding='utf-8')
    # Select jQuery's private CommonJS export, even on pages with an AMD loader.
    return ('const done = arguments[arguments.length - 1];\n'
            'const module = {exports: {}}, define = undefined;\n' + jquery + '\n;\n' + collector)


def collect_bonus_links(session, stop, url=None):
    browser = session.browser()
    if url is not None:
        browser.set_page_load_timeout(30)
        browser.get(url)
    reply = browser.execute_async_script(collector_bundle())
    if 'error' in reply:
        raise RuntimeError(reply['error'])
    return reply['links']
