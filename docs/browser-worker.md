# Managed browser and bundled collector

The dashboard and scheduled tasks share `hm.driver.player`. Its `request` method runs a named operation on the Selenium worker, one at a time. The worker keeps the browser alive between operations. `None`, `False`, and `[]` are valid results; a handled error raises `BrowserCommandError`. A transport failure or timeout ends the session. Stop can interrupt an in-flight browser operation.

To collect bonus links from the active tab:

```python
from hm.driver import player

links = player.request('collect_bonus_links', timeout=150)
```

Pass `url=feed_url` to navigate and collect in one operation. The scheduled social task uses `HM_BONUS_PAGE_URL`, which defaults to `https://www.facebook.com/herowarsdominion`.

The worker reads jQuery and `collect-bonus-links.js` from packaged assets, then executes them together. It returns new links directly without a download, alert, or running app web server. The scheduled task hands these results to the existing pending-links workflow. `collect-bonus-links.js` is the canonical collector; the legacy `fbcollect.js` and web-served loader scripts were removed.

To test the worker and bundle in an isolated Chromium profile, set `HM_RUN_INTEGRATION_TESTS=1` and run `python -m unittest -v tests.test_bundled_collector`. This serves a local fixture feed, checks that the bundle leaves page globals alone, and exercises Stop during a blocked navigation.
