from tests import require_integration

require_integration()

import unittest

from hm.game.city.navigation import open_menu


class MyTestCase(unittest.TestCase):
    def test_open_menu(self):

        r = open_menu('arena')
        self.assertEqual(True, False)  # add assertion here


if __name__ == '__main__':
    unittest.main()
