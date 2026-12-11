"""Private command dispatcher; all handlers run serially against one session."""
import os

from .. import settings
from ..utils.log import logger
from . import BrowserSession
from .collector import collect_bonus_links

log = logger(__name__)


def open_game(session, stop, page_timeout=30):
    browser = session.browser()
    browser.set_page_load_timeout(page_timeout)
    browser.get(settings.APP_GAME_URL)


def page_info(session, stop):
    browser = session.browser()
    return {'pid': browser.browser_pid, 'url': browser.current_url,
            'ready': browser.execute_script('return document.readyState')}


def fetch_stats(session, stop, **args):
    from ..game.stats import fetch_stats_with_retries
    return fetch_stats_with_retries(session, stop, **args)


COMMANDS = {'open_game': open_game, 'page_info': page_info, 'fetch_stats': fetch_stats,
            'collect_bonus_links': collect_bonus_links}


def run_worker(channel, stop, identity, ingest_ep):
    if ingest_ep:
        os.environ['HM_BUS_INGEST_ENDPOINT'] = ingest_ep
    session = BrowserSession(identity)
    try:
        while not stop.is_set():
            if not channel.poll(.2):
                continue
            request = channel.recv()
            reply = {'id': request['id']}
            try:
                handler = COMMANDS[request['command']]
                value = handler(session, stop, **request['args'])
                reply.update(ok=True, value=value)
            except Exception as exc:
                log.exception('Browser command failed: %s', request['command'])
                reply.update(ok=False, error=f'{type(exc).__name__}: {exc}')
            channel.send(reply)
    except (BrokenPipeError, EOFError):
        pass  # The parent disconnected.
    finally:
        try:
            session.quit()
        finally:
            channel.close()
