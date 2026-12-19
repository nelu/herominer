"""Opt-in end-to-end check with a local feed, private profile and no app server."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import tempfile
from threading import Event, Thread
import unittest
from unittest.mock import patch

from hm.driver.client import BrowserClient

TEST_SCROLL = {'settle_ms': 100, 'idle_rounds': 2, 'max_steps': 6}


@unittest.skipUnless(os.environ.get('HM_RUN_INTEGRATION_TESTS') == '1', 'requires Chromium')
class BundledCollectorTest(unittest.TestCase):
    def test_isolated_feed(self):
        paths = []
        blocked, release = Event(), Event()

        class Fixture(BaseHTTPRequestHandler):
            def do_GET(self):
                paths.append(self.path)
                if self.path == '/slow':
                    blocked.set()
                    release.wait(20)
                    return
                if self.path != '/feed':
                    if self.path == '/container':
                        body = b'''<div id="scrollview" style="height: 600px; overflow-y: auto;">
                            <div data-ad-preview="message"><div>first bonus link:
                                <a href="https://herowars.me/container-first">first</a>
                            </div></div>
                            <div id="lazy-slot"></div>
                            <div style="height: 4000px"></div>
                        </div>
                        <script>
                        let lazyLoaded = false;
                        document.getElementById('scrollview').addEventListener('scroll', () => {
                            if (lazyLoaded) return;
                            lazyLoaded = true;
                            const post = document.createElement('div');
                            post.setAttribute('data-ad-preview', 'message');
                            post.innerHTML = '<div>lazy bonus link: ' +
                                '<a href="https://herowars.me/container-lazy">lazy</a></div>';
                            document.getElementById('lazy-slot').appendChild(post);
                        });
                        </script>'''
                    else:
                        self.send_error(404)
                        return
                else:
                    body = b'''<script>
                        for (const name of ['$', 'jQuery']) Object.defineProperty(window, name, {
                            set() { throw new Error('page global overwritten'); }
                        });
                        let lazyLoaded = false;
                        window.addEventListener('scroll', () => {
                            if (lazyLoaded) return;
                            lazyLoaded = true;
                            const post = document.createElement('div');
                            post.setAttribute('data-ad-preview', 'message');
                            post.innerHTML = '<div>lazy bonus link: ' +
                                '<a href="https://bit.ly/fixture-lazy">lazy</a></div>';
                            document.getElementById('lazy-slot').appendChild(post);
                        });
                        </script>
                        <div data-ad-preview="message"><div>bonus link:
                        <a href="https://herowars.me/fixture-only">bonus</a>
                        <a href="https://herowars.me/fixture-only">duplicate</a>
                        </div></div>
                        <div id="lazy-slot"></div>
                        <div style="height: 4000px"></div>'''
                self.send_response(200)
                self.send_header('Content-Type', 'text/html')
                self.end_headers()
                self.wfile.write(body)

        with tempfile.TemporaryDirectory() as tmp:
            env = {'HM_HEADLESS': '1', 'HM_SELENIUM_DATA': str(Path(tmp) / 'profile'),
                   'HM_DATA_DIR': tmp, 'HM_PROFILE_DIR': str(Path(tmp) / 'state')}
            with patch.dict(os.environ, env), ThreadingHTTPServer(('127.0.0.1', 0), Fixture) as server:
                thread = Thread(target=server.serve_forever, daemon=True)
                thread.start()
                client = BrowserClient()
                try:
                    url = f'http://127.0.0.1:{server.server_port}/feed'
                    self.assertEqual(
                        client.request('collect_bonus_links', 120, url=url,
                                       config={'scroll': TEST_SCROLL}),
                        ['https://herowars.me/fixture-only', 'https://bit.ly/fixture-lazy'])
                    worker = client.selenium_worker
                    self.assertEqual(
                        client.request('collect_bonus_links', 30,
                                       config={'scroll': TEST_SCROLL}), [])
                    self.assertIs(client.selenium_worker, worker)
                    self.assertEqual(
                        client.request('collect_bonus_links', 120,
                                       url=f'http://127.0.0.1:{server.server_port}/container',
                                       config={'scroll': TEST_SCROLL}),
                        ['https://herowars.me/container-first',
                         'https://herowars.me/container-lazy'])
                    self.assertIs(client.selenium_worker, worker)
                    self.assertFalse(any(path.startswith('/static/') for path in paths), paths)
                    # A blocked navigation must not hold the lifecycle lock or
                    # prevent Stop from reaping the owned browser and driver.
                    with ThreadPoolExecutor(1) as pool:
                        slow = pool.submit(client.request, 'collect_bonus_links', 40,
                                           url=url.replace('/feed', '/slow'),
                                           config={'scroll': TEST_SCROLL})
                        try:
                            self.assertTrue(blocked.wait(5))
                            client.stop_chromium()
                            with self.assertRaises((OSError, EOFError)):
                                slow.result(timeout=3)
                        finally:
                            release.set()
                    self.assertIsNone(client.owned_browser())
                    self.assertTrue(client.request('page_info', 120)['pid'])
                    self.assertIsNot(client.selenium_worker, worker)
                finally:
                    try:
                        client.stop_chromium()
                    finally:
                        server.shutdown()
                        thread.join(5)
