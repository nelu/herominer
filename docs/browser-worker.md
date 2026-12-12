# Managed browser and bundled collector

The dashboard and scheduled tasks share `hm.driver.player`. Its `request` method runs a named operation on the Selenium worker, one at a time. The worker keeps the browser alive between operations. `None`, `False`, and `[]` are valid results; a handled error raises `BrowserCommandError`. A transport failure or timeout ends the session. Stop can interrupt an in-flight browser operation.

To collect bonus links from the active tab:

```python
from hm.driver import player

links = player.request('collect_bonus_links', timeout=180)
```

Pass `url=feed_url` to navigate and collect in one operation. The scheduled social task reads `page_url` from `social.json`, which defaults to `https://www.facebook.com/herowarsdominion`.

The worker reads jQuery and `collect-bonus-links.js` from packaged assets, then executes them together. `social.json` supplies the post/link selectors, allowed link hosts, cookie prefix/age, and the scroll budget. Bonus links are read from each matching anchor's `href`; `bit.ly` and `herowars.me` hosts are accepted. The collector waits for the page to load, harvests the DOM, scrolls the active feed target (window or scroll container such as `#scrollview`) to trigger lazy-loaded posts, and harvests again after each step. It stops on `max_steps`, `max_distance_px`, `idle_rounds` without new content, or the `deadline_ms` backstop. It returns new links directly without a download, alert, or running app web server. The scheduled task hands these results to the existing pending-links workflow.

`collect-bonus-links.js` is the canonical collector; the legacy `fbcollect.js` and web-served loader scripts were removed. The social component keeps its chat task and announce template under `social.json`:

```json
{
  "collector": {
    "post_selector": "div[data-ad-preview*='message']",
    "link_selector": "a[href]",
    "link_hosts": ["bit.ly", "herowars.me"],
    "cookie_prefix": "vbl_",
    "cookie_days": 7,
    "scroll": {
      "step_ratio": 0.85,
      "settle_ms": 1200,
      "idle_rounds": 3,
      "max_steps": 20,
      "max_distance_px": 30000,
      "deadline_ms": 120000
    }
  },
  "templates": {"announce_chat_msg": "Bonus links posted: {{ links | join(\" \") }} -- HeroMiner"},
  "tasks": {
    "game.social.check_bonus_links": {"interval": "3 hours"},
    "game.chat.announce_bonus_links": {"tags": ["chat", "social"], "interval": "1 hour"}
  }
}
```

To test the worker and bundle in an isolated Chromium profile, set `HM_RUN_INTEGRATION_TESTS=1` and run `python -m unittest -v tests.test_bundled_collector tests.test_social_config`. The collector test serves a local fixture feed, appends a post only after scrolling, checks that the bundle leaves page globals alone, and exercises Stop during a blocked navigation.

## Daemon lifecycle

`[migration] lifecycle = oslo` selects the supervised lifecycle in `hm.lifecycle`; the default `native` value keeps the previous daemon path. The lifecycle starts facilities in this order: bus, web, jobs, driver. It stops them in this order: web, jobs, driver, bus.

Each facility stop has a five-second budget. A facility that exceeds it is logged as `shutdown: <facility> did not stop within 5.0s` and the remaining facilities still stop, so the process can exit even when the browser is wedged. The shutdown RPC sets an event and returns `{"stopping": true}`; the bus is stopped last, after the reply has been written. Ctrl+C and console close request the same stop path.

