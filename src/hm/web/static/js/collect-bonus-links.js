// Entry point of the Selenium bundle. `module.exports` is the bundled jQuery.
// Scrolls the feed so lazily mounted posts are harvested, then returns {links, diagnostics}.
(function ($, complete, options) {
    const defaults = {
        post_selector: "div[data-ad-preview*='message']",
        link_selector: 'a[href]',
        link_hosts: ['bit.ly', 'herowars.me'],
        link_protocols: ['http:', 'https:'],
        cookie_prefix: 'vbl_',
        cookie_days: 7,
        scroll: {
            step_ratio: 0.85,
            settle_ms: 1200,
            idle_rounds: 3,
            max_steps: 20,
            max_distance_px: 30000,
            deadline_ms: 120000
        }
    };

    function merge(base, extra) {
        const merged = Object.assign({}, base, extra || {});
        merged.scroll = Object.assign({}, base.scroll, (extra && extra.scroll) || {});
        return merged;
    }

    const config = merge(defaults, options);
    const scroll = config.scroll;
    const hosts = (Array.isArray(config.link_hosts) ? config.link_hosts : [config.link_hosts])
        .map(host => String(host).toLowerCase());
    const protocols = Array.isArray(config.link_protocols) ? config.link_protocols : [config.link_protocols];
    const links = [];
    const found = new Set();
    const seen = new Set(document.cookie.split(/;\s*/).map(cookie => cookie.split('=')[0]));
    const started = Date.now();

    function hostAllowed(hostname) {
        hostname = String(hostname || '').toLowerCase();
        return hosts.some(host => hostname === host || hostname.endsWith('.' + host));
    }

    function harvest() {
        const posts = $(config.post_selector);
        const stats = {posts: posts.length, candidates: 0};
        posts.find(config.link_selector).each(function () {
            stats.candidates++;
            const raw = ($(this).attr('href') || '').trim();
            if (!raw) return;
            let url;
            try { url = new URL(raw, document.baseURI); } catch (error) { return; }
            if (!protocols.includes(url.protocol) || !hostAllowed(url.hostname)) return;
            const link = url.href;
            const key = config.cookie_prefix + encodeURIComponent(link);
            if (seen.has(key) || found.has(link)) return;
            found.add(link);
            seen.add(key);
            links.push(link);
            document.cookie = key + '=1; max-age=' + (config.cookie_days * 86400) + '; path=/';
        });
        return stats;
    }

    function delay(ms) {
        return new Promise(function (resolve) { setTimeout(resolve, ms); });
    }

    function documentReady() {
        return new Promise(function (resolve) {
            if (document.readyState === 'complete') return resolve();
            const finish = function () { resolve(); };
            window.addEventListener('load', finish, {once: true});
            setTimeout(finish, 10000);
        });
    }

    function pageHeight() {
        const root = document.scrollingElement || document.documentElement;
        return Math.max(
            root ? root.scrollHeight : 0,
            document.body ? document.body.scrollHeight : 0,
            document.documentElement ? document.documentElement.scrollHeight : 0
        );
    }

    function targetHeight(target) {
        if (!target || !target.element) return pageHeight();
        return Math.max(pageHeight(), target.element.scrollHeight || 0);
    }

    function scrollTarget() {
        const root = document.scrollingElement || document.documentElement;
        const rootOverflow = root
            ? Math.max(0, (root.scrollHeight || 0) - (window.innerHeight || root.clientHeight || 0))
            : 0;
        let best = root ? {element: root, window: true, overflow: rootOverflow} : null;

        const candidates = document.querySelectorAll(
            '[role="feed"], [role="main"], main, #scrollview, [data-testid="scrollview"]'
        );
        for (const element of candidates) {
            if (element === root) continue;
            const style = window.getComputedStyle(element);
            if (!/(auto|scroll)/.test(style.overflowY)) continue;
            const overflow = Math.max(0, (element.scrollHeight || 0) - (element.clientHeight || 0));
            if (overflow < 200) continue;
            if (!best || overflow > best.overflow) {
                best = {element: element, window: false, overflow: overflow};
            }
        }
        return best;
    }

    function advance(target) {
        if (!target || !target.element) return 0;
        const element = target.element;
        const view = target.window
            ? (window.innerHeight || document.documentElement.clientHeight)
            : element.clientHeight;
        const before = target.window
            ? (window.pageYOffset || element.scrollTop)
            : element.scrollTop;
        const next = Math.min(element.scrollHeight,
                              before + Math.max(view * scroll.step_ratio, 200));
        if (target.window) window.scrollTo(0, next);
        else element.scrollTop = next;
        const after = target.window
            ? (window.pageYOffset || element.scrollTop)
            : element.scrollTop;
        return Math.max(0, after - before);
    }

    function targetInfo(target) {
        if (!target || !target.element) return null;
        const element = target.element;
        return {
            tag: element.tagName,
            id: element.id,
            role: element.getAttribute('role'),
            window: target.window,
            overflow: target.overflow,
            scrollHeight: element.scrollHeight,
            clientHeight: element.clientHeight,
            scrollTop: element.scrollTop
        };
    }

    async function run() {
        await documentReady();
        await delay(scroll.settle_ms);
        let harvested = harvest();

        let lastCount = links.length;
        let lastPosts = harvested.posts;
        let lastTarget = scrollTarget();
        let lastHeight = targetHeight(lastTarget);
        let idle = 0;
        let distance = 0;
        let steps = 0;

        for (let step = 0; step < scroll.max_steps; step++) {
            if (Date.now() - started >= scroll.deadline_ms) break;

            lastTarget = scrollTarget();
            const moved = advance(lastTarget);
            distance += moved;
            steps++;

            await delay(scroll.settle_ms);
            harvested = harvest();

            lastTarget = scrollTarget();
            const height = targetHeight(lastTarget);
            const grew = height > lastHeight + 8;
            const gained = links.length > lastCount;
            const morePosts = harvested.posts > lastPosts;
            idle = (grew || gained || morePosts) ? 0 : idle + 1;
            lastHeight = height;
            lastCount = links.length;
            lastPosts = harvested.posts;

            if (distance >= scroll.max_distance_px) break;
            if (idle >= scroll.idle_rounds) break;
        }

        return {
            links: links,
            diagnostics: {
                steps: steps,
                distance: distance,
                height: lastHeight,
                target: targetInfo(lastTarget),
                posts: harvested.posts,
                candidates: harvested.candidates,
                idle: idle,
                elapsed_ms: Date.now() - started,
                url: document.location.href
            }
        };
    }

    run().then(function (result) {
        complete(result);
    }).catch(function (error) {
        complete({error: String(error)});
    });
})(module.exports, done, options);
