import os
import multiprocessing
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from threading import Event
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.request import urlopen
from xml.etree import ElementTree as ET

from flask import Flask

from hm import playback, result, settings
from hm.utils import store
from hm.web.input import input_api


def serve_callbacks(root, ready):
    """Spawned process: exercise the real app registration and local HTTP boundary."""
    from werkzeug.serving import make_server
    from hm.web import WebServer
    with patch.multiple(settings, INPUT_HTTP_DIR=root/'runs',
                        APP_DATA_CACHE_DIR=root, APP_ACTIONS_CONFIG_DIR=str(root),
                        PROFILE_DIR=root/'profile',
                        STATE_DB_PATH=root/'profile'/'state.db',
                        JOBS_DB_PATH=root/'profile'/'jobs.db'):
        with make_server('127.0.0.1', 0, WebServer().app) as server:
            ready.send(server.server_port)
            ready.close()
            server.serve_forever()


class CallbackCase(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.multiple(settings, INPUT_HTTP_DIR=self.root / 'runs',
                                        APP_DATA_CACHE_DIR=self.root, APP_ACTIONS_CONFIG_DIR=str(self.root),
                                        PROFILE_DIR=self.root / 'profile',
                                        STATE_DB_PATH=self.root / 'profile' / 'state.db',
                                        JOBS_DB_PATH=self.root / 'profile' / 'jobs.db',
                                        ACTION_DRIVER_LOCATION=str(self.root / 'nonexistent-test-player.exe')))
        store.reset_connections()
        self.addCleanup(store.reset_connections)
        self.app = Flask(__name__)
        self.app.register_blueprint(input_api, url_prefix='/api/v1/input')

    def request(self, path, method='GET', **kwargs):
        return self.app.test_client().open('/api/v1/input/' + path, base_url='http://127.0.0.1',
                                           method=method, **kwargs)

    def start_run(self):
        token = playback.begin(30)
        playback.arm(token)
        response = self.request('session')
        self.assertEqual(ET.fromstring(response.data).findtext('token'), token)
        self.assertEqual(response.headers['Cache-Control'], 'no-store')
        return token


class InputHttpTests(CallbackCase):
    def test_overlapping_gets_apply_once(self):
        token = self.start_run()
        url = f'incr?run={token}&call=i&name=tower-level'
        entered, finish = Event(), Event()

        def increment(*args):
            entered.set()
            self.assertTrue(finish.wait(2))
            return 0

        with patch.object(result, 'incr', side_effect=increment) as fn, ThreadPoolExecutor(2) as pool:
            first = pool.submit(self.request, url)
            self.assertTrue(entered.wait(2))
            with self.assertRaisesRegex(playback.CallbackError, 'busy'):
                playback.begin(10)
            second = pool.submit(self.request, url)
            finish.set()
            self.assertEqual(first.result(timeout=3).data, second.result(timeout=3).data)
            self.assertEqual(fn.call_count, 1)
            self.assertEqual(self.request(url + '&amount=3').status_code, 409)

    def test_claim_and_local_only(self):
        token = playback.begin(30)
        self.assertEqual(self.request('session').status_code, 409)
        playback.arm(token)
        for kwargs, status in [({'method': 'HEAD'}, 405), ({'method': 'POST'}, 405),
                               ({'environ_overrides': {'REMOTE_ADDR': '192.0.2.1'}}, 403),
                               ({'headers': {'Host': 'elsewhere.test'}}, 403),
                               ({'headers': {'Sec-Fetch-Site': 'cross-site'}}, 403)]:
            self.assertEqual(self.request('session', **kwargs).status_code, status)
        self.assertEqual(self.request('session').status_code, 200)
        self.assertEqual(self.request('session').status_code, 409)

    def test_validate_entire_batch_before_writing(self):
        token = self.start_run()
        for op, params in [('file', 'k1=onefile.txt&v1=ok&k2=cli.path&v2=bad'),
                           ('file', 'k1=../onefile.txt&v1=bad'), ('file', 'k1=onefile.txt&s1=../x'),
                           ('stats', 'k1=x&v1=ok&k2=x&v2=y'), ('day', 'k1=x&v1=ok&k2=y'),
                           ('out', 'name=macro_result&value=1'), ('stats', 'set=config_data&k1=x&v1=y'),
                           ('action', 'value=1&value=2'), ('append', 'name=skins&value=A+B'),
                           ('file', 'k1=onefile.txt&s1=1'), ('daily', 'k1=x&v1=1')]:
            with self.subTest(op=op, params=params):
                r = self.request(f'{op}?run={token}&call=c&{params}')
                self.assertIn(r.status_code, (400, 404))
                self.assertEqual(ET.fromstring(r.data).findtext('ok'), '0')
        (settings.INPUT_HTTP_DIR/token/'slot-c-1.txt').write_bytes(b'x' * 65537)
        self.assertEqual(self.request(f'file?run={token}&call=c&k1=onefile.txt&s1=1').status_code, 413)
        self.assertFalse((self.root/'onefile.txt').exists())

    def test_slot_encoding_xpath_and_partial_failure(self):
        token = self.start_run()
        text = 'A&B + 50% <#1> Î©\\n\r\n'
        (settings.INPUT_HTTP_DIR/token/'slot-finish-1.txt').write_bytes(text.encode('utf-16'))
        with patch.object(result, 'action', return_value=0) as fn:
            r = self.request(f'action?run={token}&call=finish&slot=1')
            fn.assert_called_once_with(text)
            self.assertEqual(ET.fromstring(r.data).findtext('value'), text)
        playback.release(token)
        token = self.start_run()
        url = f'action?run={token}&call=c&value=0'
        with patch.object(result, 'write', return_value=True) as written, \
                patch.object(result, 'publish_event', side_effect=store.StoreError()):
            self.assertEqual(self.request(url).status_code, 503)
            self.assertEqual(ET.fromstring(self.request(url).data).findtext('error'), 'delivery_uncertain')
            written.assert_called_once_with('macro_result', 0)


@unittest.skipUnless(os.environ.get('HM_RUN_INTEGRATION_TESTS') == '1',
                     'Set HM_RUN_INTEGRATION_TESTS=1 to run the live driver round trip')
class InputDriverTests(CallbackCase):
    def test_real_store_and_driver(self):
        from hm.driver.macrorecorder import MacroRecorderDriver
        driver = MacroRecorderDriver()
        process = Mock(pid=123)
        tokens = []
        ctx = multiprocessing.get_context('spawn')
        reader, writer = ctx.Pipe(duplex=False)
        self.addCleanup(reader.close)
        server = ctx.Process(target=serve_callbacks, args=(self.root, writer))
        server.start()
        self.addCleanup(server.join, 5)
        self.addCleanup(server.terminate)
        writer.close()
        self.assertTrue(reader.poll(15), 'HTTP service did not start')
        port = reader.recv()

        def get_xml(endpoint):
            with urlopen(f'http://127.0.0.1:{port}/api/v1/input/{endpoint}', timeout=3) as reply:
                return ET.fromstring(reply.read())

        def claim():
            response = get_xml('session')
            token = response.findtext('token')
            self.assertTrue(token)
            self.assertNotIn(token, tokens)
            tokens.append(token)
            return token

        def timeout_launch(_):
            claim()
            return process

        with patch.object(driver, 'play_file', side_effect=timeout_launch):
            self.assertIs(driver.play_action('example', timeout=0.4), False)
        process.terminate.assert_called_once()
        process.wait.assert_called_once()
        for outcome in (0, 1, 'won'):
            def launch(_):
                token = claim()
                self.assertIs(driver.play_action('example'), False)  # busy, no second launch
                before = store.get_value('macro_result')
                late = self.request(f'action?run={tokens[-2]}&call=end&value=late')
                self.assertEqual(late.status_code, 409)
                self.assertEqual(store.get_value('macro_result'), before)
                r = get_xml(f'action?run={token}&call=end&value={outcome}')
                self.assertEqual(r.findtext('value'), str(outcome))
                return process

            with patch.object(driver, 'play_file', side_effect=launch):
                actual = driver.play_action('example', timeout=3)
            self.assertIs(type(actual), type(outcome))
            self.assertEqual(actual, outcome)
            self.assertEqual(store.get_value('macro_result'), outcome)

        token = self.start_run()

        def send(op, query, call):
            r = self.request(f'{op}?run={token}&call={call}&{query}')
            self.assertEqual(ET.fromstring(r.data).findtext('ok'), '1', r.data)

        from hm.utils.session import daily, status
        send('day', 'set=status&k1=tower-level&v1=01', 'd')
        self.assertGreater(store.hash_ttl(f'status:{date.today()}'), 172790)
        send('complete', 'name=tower-battles', 'flag')
        self.assertTrue(daily().is_complete('tower-battles'))
        send('incr', 'name=tower-level&amount=2', 'i')
        send('incr', 'name=tower-level&amount=2', 'i')
        self.assertEqual(daily().get('tower-level'), 3)
        send('out', 'name=is_on_main_screen&value=0', 'o')
        self.assertEqual(store.get_value('is_on_main_screen'), '0')
        send('stats', 'set=hero&k1=skins&v1=old', 's1')
        send('stats', 'set=hero&k1=skins&v1=base', 's2')
        text = 'A&B + 50% #1\\n\nÎ©'
        (settings.INPUT_HTTP_DIR/token/'slot-a-1.txt').write_text(text, encoding='utf-8', newline='')
        send('append', 'set=hero&name=skins&slot=1', 'a')
        send('append', 'set=hero&name=skins&slot=1', 'a')
        self.assertEqual(status('hero').get('skins'), 'base' + text)
        send('file', 'k1=onefile.txt&v1=12x34', 'f')
        self.assertEqual((self.root/'onefile.txt').read_bytes(), b'12x34')

