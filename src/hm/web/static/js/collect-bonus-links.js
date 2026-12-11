// Entry point of the Selenium bundle. `module.exports` is the bundled jQuery.
(function ($, complete) {
    $(function () {
        try {
            const links = [];
            const seen = new Set(document.cookie.split(/;\s*/).map(cookie => cookie.split('=')[0]));
            $("div[data-ad-preview*='message']").find("div:contains('link') a:contains('bit.ly')").each(function () {
                const text = $(this).text().trim();
                let url;
                try { url = new URL(text); } catch { return; }
                if (!['http:', 'https:'].includes(url.protocol) || url.hostname !== 'bit.ly') return;
                const key = 'vbl_' + text;
                if (seen.has(key) || seen.has('vbl_' + encodeURIComponent(text))) return;
                seen.add(key);
                links.push(text);
                document.cookie = key + '=1; max-age=604800; path=/';
            });
            complete({links});
        } catch (error) {
            complete({error: String(error)});
        }
    });
})(module.exports, done);
