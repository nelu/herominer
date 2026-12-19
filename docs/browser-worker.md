# Managed browser and bundled collector

The dashboard and scheduled tasks share `hm.driver.runtime.player`. Its `request` method runs a named operation on the Selenium worker, one at a time. The worker keeps the browser alive between operations. `None`, `False`, and `[]` are valid results; a handled error raises `BrowserCommandError` from `hm.driver.exceptions`. A transport failure or timeout ends the session. Stop can interrupt an in-flight browser operation.

## Driver dashboard

The Driver panel shows PID and process uptime for managed and detected external processes. For managed Chromium it also shows the open tab/window count and the URL of the current WebDriver tab. For managed Macro Recorder it shows Busy or Idle and the script path during playback. Uptime is recalculated when the dashboard redraws, including on status updates and incoming log messages.

While the dashboard is open, the server samples the managed Chromium session with `page_details` at most every 5 seconds. The command only reads the existing session and skips a sample if another Selenium command is in flight. By default, the panel keeps the last known tabs and URL during macro playback. Enable `[driver] probe_while_playing` (or `HM_DRIVER_PROBE_WHILE_PLAYING=1`) to sample during playback at most every 30 seconds. This setting can be changed at runtime.

A probe that does not return within 3 seconds (10 seconds during playback) triggers immediate teardown of the managed Chromium session. With probing enabled during playback, that can interrupt the macro.

## Bundled collector

When `fetch_stats` exhausts its retries, it raises `BrowserCommandError` and stops
the Selenium worker. Recovery also closes all processes running the configured
browser executable, including manually opened windows, and reaps leftover worker
children. The next request starts a new worker. By default, Selenium uses the
system Brave profile and stores ChromeDriver in `data/browser/drivers`.

To collect bonus links from the active tab:

```python
from hm.driver.runtime import player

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

The daemon runs the supervised lifecycle in `hm.lifecycle` on the `oslo.service` threading backend. The lifecycle starts facilities in this order: bus, web, jobs, driver. It stops them in this order: web, jobs, driver, bus.

One monotonic **ten-second total budget** starts at the first shutdown request.
Each facility has a two-second wait cap within that remaining budget; a blocked
facility cannot consume a new full timeout for every subsequent stage. The
watchdog reserves the final second for Windows process termination and
forces exit at 9.0 seconds if cleanup remains incomplete.

Clean requested shutdown exits `0`. Startup/service failures are nonzero;
deadline exhaustion and forced process exit use `2`. A blocked facility is logged
as `shutdown: <facility> blocked; elapsed=... remaining=...`. Only processes owned
by the daemon are eligible for driver cleanup. Emergency reaping bypasses the
driver locks that may be wedged.

The shutdown RPC sets the shared event and returns `{"stopping": true}`. The
updated ZeroMQ client confirms receipt on the same connection before the bus
closes and removes its endpoint file. Legacy clients retain a bounded transport
drain. SIGINT/SIGTERM and Ctrl+C request the same shutdown path; Windows console
close is not asserted to be equivalent to a Python signal.

Startup is guarded against re-entry. Readiness failures stop dependent startup
and clean up the partially started services. Clean restart creates a new
lifecycle and web server. Cancelling an asyncio job does not terminate its native
executor thread: the service waits for actual executor completion, with the
process watchdog as the final bound.

The lifecycle accepts an injected policy and a nonblocking timeout-report hook
for the configuration, budget and diagnostics migrations. See
`docs/migration/app/step-1-migration.md` for source/packaged acceptance commands
and the adoption-gate evidence.
