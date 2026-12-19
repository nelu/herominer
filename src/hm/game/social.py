import glob
import os
from pathlib import Path
from uuid import uuid4
from urllib.parse import urlparse
from ..config.opts import CONF
from ..driver.config import JSONConfig
from ..driver.runtime import player as driver
from ..utils import session
from .lifecycle import close_game
from ..utils.log import logger

log = logger(__name__)

DEFAULT_NAVIGATION_TIMEOUT_MS = 30000
DEFAULT_SCROLL_DEADLINE_MS = 120000
LEGACY_LINK_SELECTOR = "div:contains('link') a:contains('bit.ly')"


def _migrate_collector(conf):
    collector = conf.setdefault('collector', {})
    changed = False

    hosts = collector.get('link_hosts')
    if not isinstance(hosts, list) or not hosts:
        hosts = [hosts] if hosts else ['bit.ly', 'herowars.me']
        collector['link_hosts'] = hosts
        changed = True
    if 'herowars.me' not in hosts:
        hosts.append('herowars.me')
        changed = True

    if collector.get('link_selector') == LEGACY_LINK_SELECTOR:
        collector['link_selector'] = 'a[href]'
        changed = True

    return changed


def config():
    conf = JSONConfig('social.json')
    if _migrate_collector(conf):
        conf.save()
    return conf


def _collector_timeout(collector_conf):
    collector_conf = collector_conf or {}
    navigation_ms = collector_conf.get('navigation_timeout_ms', DEFAULT_NAVIGATION_TIMEOUT_MS)
    scroll = collector_conf.get('scroll') or {}
    deadline_ms = scroll.get('deadline_ms', DEFAULT_SCROLL_DEADLINE_MS)
    return int(navigation_ms / 1000 + deadline_ms / 1000 + 30)


def is_valid_url(url):
    try:
        # Parse the URL
        parsed = urlparse(url)
        # Check if scheme and netloc are present
        return all([parsed.scheme, parsed.netloc])
    except Exception:
        return False


def find_most_recent_file_with_prefix(directory, prefix):
    # Use glob to find all files matching the prefix
    pattern = os.path.join(directory, f"{prefix}*")
    files = glob.glob(pattern)

    # If no matching files are found, return None
    if not files:
        return None

    # Find the most recent file based on modification time
    most_recent_file = max(files, key=os.path.getmtime)
    return most_recent_file


def open_link(url):
    session.persist("social-bonus-url.txt", f"--start-maximized \"{url}\"", str(Path(CONF.paths.share_dir) / 'social'))
    r = driver.start("social/open-bonus-link")
    driver.close_browser()

    r or log.info(f"open_link: invalid link - {url}")

    return r


def parse_urls(lines):
    valid_urls = []

    for line in lines:
        url = line.strip()  # Remove whitespace and newline characters
        url and is_valid_url(url) and valid_urls.append(url)

    return valid_urls


def open_latest_links():
    latest_file = find_most_recent_file_with_prefix(str(Path(CONF.paths.share_dir) / 'social'), "latest-links-")
    log.info(f"open_latest_links: {latest_file}")

    if not latest_file:
        return False

    valid_urls = []

    # Read the file line by line
    with open(latest_file, 'r') as file:
        for url in parse_urls(file):
            open_link(url) and valid_urls.append(url)

    set_valid_bonus_links(valid_urls)

    log.info(f"open_latest_links: Found links {len(valid_urls)}")

    remove_file(os.path.basename(latest_file))

    return len(valid_urls)


def get_valid_bonus_links():
    return session.read_session('social_valid_links')


def set_valid_bonus_links(valid_urls):
    return session.write('social_valid_links', valid_urls)


def delete_valid_bonus_links():
    return session.remove_entry('social_valid_links')


def remove_file(name):
    log.info(f"remove_file: {name}")
    return session.remove_file(name, str(Path(CONF.paths.share_dir) / 'social'))


def check_bonus_links():
    log.info("check_bonus_links: Social pages for bonus links")
    conf = config()
    collector_conf = conf.get('collector') or {}
    page_url = conf.get('page_url')
    page_url or log.warning("check_bonus_links: missing social.json page_url; using the active tab")
    close_game()
    try:
        links = driver.request('collect_bonus_links', timeout=_collector_timeout(collector_conf),
                               url=page_url, config=collector_conf)
        if links:
            # Preserve the pending-file handoff to open_latest_links/chat.
            session.persist(f'latest-links-{uuid4().hex}.txt', '\n'.join(links), str(Path(CONF.paths.share_dir) / 'social'))
        has_new = bool(links)
    finally:
        driver.stop_chromium()  # Release the profile before launching playback.

    log.debug(f"check_bonus_links: has new links - {has_new}")

    # wait for chat announce to finish removing the previous links
    # before processing another dontloaded links file
    if not get_valid_bonus_links():
        open_latest_links() and log.info("check_bonus_links: Got new social bonus links to announce")

    close_game()
