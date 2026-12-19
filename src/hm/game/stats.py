import time

from .. import state
from ..driver.exceptions import BrowserCommandError, BrowserRetriesExhausted
from ..config.opts import CONF
from ..utils.log import logger
from ..utils.data_model import DataModel
from ..utils.service import GracefulExit

log = logger(__name__)


def fetch_stats(session, stop, timeout=100, close_tab=False):
    browser = None
    try:
        browser = session.browser()
        browser.set_page_load_timeout(timeout)
        del browser.requests  # Only consider traffic from this navigation.
        browser.get(CONF.game.url)

    except (KeyboardInterrupt, GracefulExit) as e:
        raise
    except Exception as e:
        log.exception(f'get_game_stats: Failed to start driver {e}')
        session.quit()
        return False

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and not stop.is_set():
        if state.STOP_SIGNALED:
            raise GracefulExit()
        try:
            request = browser.wait_for_request(
                pat=r".*\/api\/$",
                timeout=max(0, deadline - time.monotonic())
            )
        except (KeyboardInterrupt, GracefulExit) as e:
            raise
        except Exception as e:
            log.exception('get_game_stats: wait_for_request failure')
            return False

        matches = session.ajax_requests(url_pattern=r".*\/api\/$",
                                       body_pattern=r".*userGetInfo.*",
                                       content_type_filter=None)
        if matches.__len__():
            item = matches.pop()
            data = item.get('data') and item['data'].get('results')
            if data:
                if close_tab:
                    session.close_selenium()
                return data
            else:
                log.error('get_game_stats: Failed to get game stats - result: ', item)
                # retry
        stop.wait(.2)
    log.error('get_game_stats: Failed to get game stats')
    session.close_selenium()

    return False


def fetch_stats_with_retries(session, stop_event, attempt_timeout=100, max_retries=5, close_tab=False):
    for attempt in range(max_retries):
        if stop_event.is_set():
            return None

        log.info(f"fetch_stats_wrap: Attempting to get stats (attempt {attempt + 1}/{max_retries})")
        response = fetch_stats(session, stop_event, timeout=attempt_timeout, close_tab=close_tab)

        if response:
            return response

    if max_retries <= 0 or stop_event.is_set():
        return None
    raise BrowserRetriesExhausted(f'Failed to fetch game stats after {max_retries} attempts')
    # if response:
    #     queue.put({"data": response})  # ✅ Send result to parent process
    #     # Wait for shutdown signal
    #     log.info("[fetch_stats_wrap] Waiting for stop_event...")
    #     stop_event.wait()  # ⏳ blocks here until parent sets it
    # else:
    #     queue.put({"error": "no-attempts", "success": False})

    #player.stop()


class GameStats:
    api_response: [dict] = None
    data: DataModel = None

    def __init__(self):
        self.data = DataModel("game_stats")

    def get_data(self, field=None):
        self.data.store.count() or self.update_stats()

        if not field:
            return self.data.all()
        return self.data.get_item(field)

    def get_stats(self, timeout=100, max_retries=5, close_tab=False):
        # The worker also imports this module for the capture functions above.
        from ..driver.runtime import player

        try:
            # Budget for navigation, API capture, and WebDriver startup/cleanup on each attempt.
            request_timeout = max(1, max_retries) * (2 * timeout + 90)
            self.api_response = player.request('fetch_stats', timeout=request_timeout,
                                               attempt_timeout=timeout, max_retries=max_retries,
                                               close_tab=close_tab)
        except (BrowserCommandError, EOFError, OSError):
            log.exception('Failed to fetch browser stats')
            self.api_response = None
        return self.api_response
        # return fetch_stats( timeout=100, max_retries=5, close_tab=False)

    def save_stats(self):
        """
        Saves all key-value pairs from api_response into the data store.
        """
        if not self.api_response:
            return False

        for item in self.api_response:
            self.data.store.set(item['ident'], item['result']['response'])

        return True

    def heroes_stats(self, hero_id=None, *, cached_only=False):
        data = self.data.get_item('heroGetAll') if cached_only else self.get_data('heroGetAll')
        return data and (hero_id is None and data or data.get(f"{hero_id}"))

    def reset_stats(self):
        self.api_response = None

    def update_stats(self):
        if self.api_response:
            return True

        return not self.api_response and (self.get_stats(close_tab=False)
                                          and self.save_stats()
                                          or log.error("update_stats: Failed to get game stats"))
