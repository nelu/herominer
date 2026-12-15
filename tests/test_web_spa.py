"""Opt-in Chromium smoke test. Uses only the local test server and profile."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tests.config_helpers import config_overrides


@unittest.skipUnless(os.environ.get('HM_RUN_WEB_SPA_TESTS') == '1', 'requires Chrome/WebDriver')
class WebSpaTest(unittest.TestCase):
    def test_navigation_modals_runtime_and_logs_share_one_socket(self):
        from selenium import webdriver
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support.ui import WebDriverWait
        from hm.utils import store
        from hm.utils.bus import bus
        from hm.web.websocket_server import SocketIOWebServer

        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(config_overrides(paths__profile_dir=str(root / 'profile'), paths__config_dir=str(root / 'config'),
                                          game__url='https://before.example/', logging__bus_enabled=True, logging__verbosity=2))
        self.addCleanup(store.reset_connections)
        bus.start(bind_tcp=False, write_endpoint_file=False)
        self.addCleanup(bus.stop)
        self.enterContext(patch('hm.web.websocket_server.task_snapshot', return_value={
            'sample': {'id': 'sample', 'name': 'Sample task', 'task_result': True, 'type': 'persistent'},
        }))
        server = SocketIOWebServer(host='127.0.0.1', port=0)
        self.addCleanup(server.stop)
        server.start()
        origin = f'http://127.0.0.1:{server._server.server_port}'
        options = webdriver.ChromeOptions()
        options.add_argument('--headless=new')
        options.add_argument('--window-size=1280,950')
        browser = webdriver.Chrome(options=options)
        self.addCleanup(browser.quit)
        wait = WebDriverWait(browser, 12)

        def find(selector):
            return browser.find_element(By.CSS_SELECTOR, selector)

        def click(text):
            wait.until(lambda _: browser.find_element(By.LINK_TEXT, text)).click()

        def assert_table_card():
            table = wait.until(lambda _: find('main .card > .card-body > .table-responsive > table'))
            self.assertGreater(browser.execute_script(
                "return parseFloat(getComputedStyle(arguments[0].closest('.card')).borderTopLeftRadius)", table), 0)

        browser.get(origin)
        wait.until(lambda _: 'Live' in find('summary').text)
        self.assertIn('Player Overview', find('main').text)
        nav_icon = find('.main-nav .bi-speedometer2')
        self.assertTrue(browser.execute_async_script("""
            const [icon, done] = arguments;
            const glyph = getComputedStyle(icon, '::before');
            if (glyph.content === 'none' || glyph.fontFamily !== 'bootstrap-icons') return done(false);
            document.fonts.load('1em bootstrap-icons').then(fonts => done(fonts.length > 0), () => done(false));
        """, nav_icon))
        self.assertEqual(find('.main-nav .active').value_of_css_property('border-bottom-width'), '3px')
        start_socket, = list(server.socketio.server.manager.get_participants('/', None))
        log_panel = find('details')
        click('Tasks')
        wait.until(lambda _: 'Scheduled Tasks' in find('main').text)
        assert_table_card()
        wait.until(lambda _: find('tbody .status-indicator.bg-success'))
        find('th[aria-sort="none"] button').click()
        wait.until(lambda _: find('th[aria-sort="ascending"] .bi-sort-up'))
        click('Heroes')
        wait.until(lambda _: find('tbody .status-indicator.bg-secondary'))
        assert_table_card()
        find('tbody tr button:nth-child(2)').click()
        wait.until(lambda _: find('.modal.show .ace_editor'))
        browser.back()
        wait.until(lambda _: not browser.find_elements(By.CSS_SELECTOR, '.modal-backdrop'))
        self.assertEqual(browser.current_url, origin + '/heroes/')
        self.assertFalse(find('body').get_attribute('class'))
        click('Configurations')
        wait.until(lambda _: 'https://before.example/' in find('main').text)
        assert_table_card()
        self.assertNotEqual(find('main .nav-pills .active').value_of_css_property('border-radius'), '0px')
        self.assertFalse(browser.find_elements(By.CSS_SELECTOR, '[aria-label="Edit paths.config_dir"]'))
        find('[aria-label="Search runtime options…"]').send_keys('HM_GAME_URL')
        wait.until(lambda _: find('[aria-label="Edit game.url"]')).click()
        value = wait.until(lambda _: find('.modal.show #runtime-edit-value'))
        value.clear()
        value.send_keys('https://after.example/')
        wait.until(lambda _: find('.modal.show button[type="submit"]:enabled')).click()
        wait.until(lambda _: 'https://after.example/' in find('main').text)
        wait.until(lambda _: 'Runtime configuration updated: game.url' in find('.log-output').text)
        wait.until(lambda _: not browser.find_elements(By.CSS_SELECTOR, '.modal-backdrop'))
        click('Configuration Files')
        assert_table_card()
        wait.until(lambda _: find('[aria-label="Search configurations…"]')).send_keys('heroes-grow-list')
        wait.until(lambda _: find('[aria-label="Edit heroes-grow-list"]')).click()
        wait.until(lambda _: find('.modal.show button[type="submit"]:enabled'))
        browser.execute_script("ace.edit(document.querySelector('.modal.show .ace_editor')).setValue('spa test text', -1)")
        find('.modal.show button[type="submit"]').click()
        wait.until(lambda _: not browser.find_elements(By.CSS_SELECTOR, '.modal-backdrop'))
        self.assertEqual((root / 'config' / 'heroes-grow-list').read_text(encoding='utf-8'), 'spa test text')
        browser.back()
        wait.until(lambda _: 'Effective settings' in find('main').text)
        self.assertEqual(log_panel, find('details'))
        self.assertEqual(list(server.socketio.server.manager.get_participants('/', None)), [start_socket])
