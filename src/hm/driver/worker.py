"""Private command dispatcher; all handlers run serially against one session."""
import json

from selenium.common.exceptions import WebDriverException

from ..config.opts import CONF
from ..config.runtime import config_manager
from ..utils.log import logger
from .browser import BrowserSession
from .collector import collect_bonus_links
from .exceptions import BrowserRetriesExhausted

log = logger(__name__)


def open_game(session, stop, page_timeout=30):
    browser = session.browser()
    browser.set_page_load_timeout(page_timeout)
    browser.get(CONF.game.url)


def page_info(session, stop):
    browser = session.browser()
    return {'pid': browser.browser_pid, 'url': browser.current_url,
             'ready': browser.execute_script('return document.readyState')}


def page_details(session, stop):
    browser = session.selenium  # Never call session.browser(): it can launch Chromium.
    if browser is None:
        return None
    details = {}
    try:
        details['tabs'] = len(browser.window_handles)
    except WebDriverException:
        pass
    try:
        details['url'] = browser.current_url
    except WebDriverException:
        pass  # The current tab may have closed even though other tabs are open.
    return details or None


def fetch_stats(session, stop, **args):
    from ..game.stats import fetch_stats_with_retries
    return fetch_stats_with_retries(session, stop, **args)


COMMANDS = {'open_game': open_game, 'page_info': page_info, 'page_details': page_details, 'fetch_stats': fetch_stats,
            'collect_bonus_links': collect_bonus_links}


def _apply_config_payload(payload):
    """Apply one bus/pipe payload; return its revision for the acknowledgement."""
    if not isinstance(payload, dict):
        return None
    config_manager.apply_event(payload)
    for change in payload.get('changes') or ():
        if isinstance(change, dict) and change.get('group') == 'json':
            from .config import invalidate_config_cache
            invalidate_config_cache(change.get('name'))
    return payload.get('revision')


def _subscribe(pub_ep):
    if not pub_ep:
        return None, None
    import zmq
    context = zmq.Context(io_threads=1)
    sock = context.socket(zmq.SUB)
    sock.setsockopt(zmq.LINGER, 0)
    sock.connect(pub_ep)
    sock.setsockopt_string(zmq.SUBSCRIBE, 'config.changed')
    return context, sock


def run_worker(channel, stop, identity, ingest_ep, config_values=None,
               revision=0, pub_ep=None):
    if config_values:
        from ..config.opts import apply_snapshot
        apply_snapshot(config_values)
    config_manager.prime(revision)
    if ingest_ep:
        CONF.set_override('ingest_endpoint', ingest_ep, group='logging')

    context, config_sub = _subscribe(pub_ep)
    session = BrowserSession(identity)
    try:
        channel.send({'type': 'config_ready', 'revision': config_manager.revision})
        while not stop.is_set():
            if config_sub is not None and config_sub.poll(0):
                frames = config_sub.recv_multipart()
                if len(frames) >= 2:
                    try:
                        payload = json.loads(frames[1].decode('utf-8'))
                    except (UnicodeDecodeError, json.JSONDecodeError):
                        payload = None
                    applied = _apply_config_payload(payload)
                    if applied is not None:
                        channel.send({'type': 'config_applied', 'revision': applied})

            if not channel.poll(.2):
                continue
            request = channel.recv()
            if request.get('type') == 'config_update':
                applied = _apply_config_payload(request.get('payload') or {})
                channel.send({'type': 'config_applied', 'revision': applied})
                continue
            reply = {'id': request['id']}
            try:
                handler = COMMANDS[request['command']]
                value = handler(session, stop, **request['args'])
                reply.update(ok=True, value=value)
            except Exception as exc:
                log.exception('Browser command failed: %s', request['command'])
                reply.update(ok=False, error=f'{type(exc).__name__}: {exc}')
                if isinstance(exc, BrowserRetriesExhausted):
                    reply['retries_exhausted'] = True
            channel.send(reply)
    except (BrokenPipeError, EOFError):
        pass  # The parent disconnected.
    finally:
        try:
            session.quit()
        finally:
            if config_sub is not None:
                config_sub.close(linger=0)
            if context is not None:
                context.term()
            channel.close()
