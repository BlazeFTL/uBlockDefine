import re
import shutil
import subprocess
import sys
import tempfile
import pathlib

ROOT = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else pathlib.Path(__file__).parent
TOUCHED_JS = []

# Run order: apply_patches.py, patch.py, patch2.py, patch3_intent_fix.py,
# patch4_geo.py, patch5_ua.py, patch6_net.py.
#
# Network side of `ua` and `intent-fix`
#
# Needs patch3_intent_fix.py, patch4_geo.py and patch5_ua.py.
# - `ua`: User-Agent (and Sec-CH-UA*) request headers, per site, through
#   webRequest.onBeforeSendHeaders. Captcha/login pages are left alone.
# - `ua`, `geo`: Web Worker scripts of matching sites get the spoofing code
#   prepended (webRequest.filterResponseData, Firefox).
#   Listeners are registered only while a `ua` or `geo` filter exists.
# - `intent-fix`: `Location: intent://...` redirects, and tab navigations to
#   intent:// URLs.
# Adds src/js/define-net.js, a lookup method on the scriptlet filtering engine,
# and three small hooks in src/js/traffic.js.


def fail(label, message):
    print(f"FAIL [{label}]: {message}", file=sys.stderr)
    sys.exit(1)


def apply(label, rel, marker, edits, append=''):
    path = ROOT / rel
    if not path.is_file():
        fail(label, f"file missing: {path}")
    text = path.read_text(encoding='utf-8')
    if rel.endswith('.js') and rel not in TOUCHED_JS:
        TOUCHED_JS.append(rel)
    if marker in text:
        print(f"SKIP [{label}]: already present")
        return
    for old, new in edits:
        if isinstance(old, re.Pattern):
            found = len(old.findall(text))
            if found != 1:
                fail(label, f"regex matched {found}x in {path}: {old.pattern[:80]}")
            text = old.sub(new, text, count=1)
        else:
            found = text.count(old)
            if found != 1:
                fail(label, f"anchor matched {found}x in {path}: {old.strip()[:80]!r}")
            text = text.replace(old, new, 1)
    path.write_text(text + append, encoding='utf-8')
    print(f"OK   [{label}]")


def create(label, rel, content):
    path = ROOT / rel
    if not path.parent.is_dir():
        fail(label, f"folder missing: {path.parent}")
    if rel.endswith('.js') and rel not in TOUCHED_JS:
        TOUCHED_JS.append(rel)
    if path.is_file() and path.read_text(encoding='utf-8') == content:
        print(f"SKIP [{label}]: up to date")
        return
    path.write_text(content, encoding='utf-8')
    print(f"OK   [{label}]")


for need in (
    'src/js/resources/define-intent.js',
    'src/js/resources/define-geo.js',
    'src/js/resources/define-ua.js',
    'src/js/resources/define-workers.js',
):
    if not (ROOT / need).is_file():
        fail('prerequisite', f"{need} missing: run patch3_intent_fix.py, patch4_geo.py and patch5_ua.py first")

create('net: define-net.js', 'src/js/define-net.js', r"""/*******************************************************************************

    uBlockOrigin Define - network side of the `ua`, `geo` and `intent-fix`
    scriptlets

    The scriptlets change what pages see. Servers see request headers,
    redirects happen before any page code runs, and workers are separate
    global scopes, so the same filters are also looked up here:

    - `ua`: set the User-Agent request header (and Sec-CH-UA* for Chromium
      profiles) of the requests made by documents of matching sites, except
      for captcha/login pages (see isProtectedUrl in resources/define-ua.js).
    - `ua`, `geo`: prepend the spoofing code to the scripts of Web Workers
      of matching sites (Firefox: webRequest.filterResponseData).
    - `intent-fix`: turn `Location: intent://...` redirects of matching sites,
      and tab navigations to `intent://` URLs, into plain web URLs.

    Listeners are only registered while at least one such filter exists.

*/

import { buildWorkerPayload, spoofWorkers } from './resources/define-workers.js';
import { domainFromHostname, hostnameFromURI } from './uri-utils.js';
import { isProtectedUrl, resolveUserAgent, userAgentSpoof } from './resources/define-ua.js';
import { resolveGeoPlace, spoofTimezone } from './resources/define-geo.js';
import { onBroadcast } from './broadcast.js';
import { parseIntentUrl } from './resources/define-intent.js';
import { proxyToStringFn } from './resources/proxy-apply.js';
import scriptletFilteringEngine from './scriptlet-filtering.js';
import µb from './background.js';

/******************************************************************************/

const state = {
    ua: false,
    geo: false,
    intent: false,
    started: false,
    listening: false,
};
const cache = new Map();
const tabHostnames = new Map();
const pendingWorkers = new Map();
const reIntent = /^\s*intent:\/\//i;
const reWorkerDest = /^(?:worker|sharedworker|serviceworker)$/;
const encoder = new TextEncoder();

/******************************************************************************/

function workerPayload(entry) {
    const fns = [ proxyToStringFn ];
    const calls = [];
    if ( entry.tz !== '' ) {
        fns.push(spoofTimezone);
        calls.push(`spoofTimezone(${JSON.stringify(entry.tz)})`);
    }
    if ( entry.uaArgs !== null ) {
        fns.push(resolveUserAgent, isProtectedUrl, userAgentSpoof);
        calls.push(`userAgentSpoof(...${JSON.stringify(entry.uaArgs)})`);
    }
    if ( calls.length === 0 ) { return ''; }
    fns.push(spoofWorkers, buildWorkerPayload);
    return buildWorkerPayload(fns, calls);
}

// What applies to documents of `hostname`
function lookup(hostname) {
    if ( hostname === '' ) { return null; }
    let entry = cache.get(hostname);
    if ( entry !== undefined ) { return entry; }
    const engine = scriptletFilteringEngine;
    const domain = domainFromHostname(hostname);
    const url = `https://${hostname}/`;
    entry = { ua: null, uaArgs: null, tz: '', intent: '', payload: '' };
    if ( state.ua ) {
        const lists = engine.lookup('ua', hostname, domain, url);
        if ( lists.length !== 0 ) {
            entry.uaArgs = lists[0];
            entry.ua = resolveUserAgent(lists[0]);
            if ( entry.ua === null ) { entry.uaArgs = null; }
        }
    }
    if ( state.geo ) {
        const lists = engine.lookup('geo', hostname, domain, url);
        if ( lists.length !== 0 ) {
            entry.tz = resolveGeoPlace(lists[0], hostname)?.tz || '';
        }
    }
    if ( state.intent ) {
        const lists = engine.lookup('intent-fix', hostname, domain, url);
        if ( lists.length !== 0 ) {
            entry.intent = lists.some(a => a.includes('any')) ? 'any' : 'yes';
        }
    }
    entry.payload = workerPayload(entry);
    if ( cache.size > 500 ) { cache.clear(); }
    cache.set(hostname, entry);
    return entry;
}

// The hostname of the document which scriptlets would run in: the loaded
// document for navigations, the document making the request otherwise.
function documentURL(details) {
    const { type, url } = details;
    if ( type === 'main_frame' || type === 'sub_frame' ) { return url; }
    return details.documentUrl || details.originUrl || url;
}

function setHeader(headers, name, value) {
    const lc = name.toLowerCase();
    for ( const header of headers ) {
        if ( header.name.toLowerCase() !== lc ) { continue; }
        header.value = value;
        return;
    }
    headers.push({ name, value });
}

function getHeader(headers, name) {
    if ( Array.isArray(headers) === false ) { return ''; }
    const lc = name.toLowerCase();
    for ( const header of headers ) {
        if ( header.name.toLowerCase() === lc ) { return header.value || ''; }
    }
    return '';
}

/******************************************************************************/

// Workers. Worker scripts must be same-origin with their creator, so the
// hostname of the script is the hostname of the document which scriptlets
// apply to. Filters are attached to the scripts of such sites, and each
// filter is told by onBeforeSendHeaders() whether it is a worker script
// (Sec-Fetch-Dest) or a regular script.

function onBeforeRequest(details) {
    if ( /^https?:/.test(details.url) === false ) { return; }
    const entry = lookup(hostnameFromURI(details.url));
    if ( entry === null || entry.payload === '' ) { return; }
    if ( µb.isTrustedSite(details.url) ) { return; }
    let filter;
    try {
        filter = browser.webRequest.filterResponseData(details.requestId);
    } catch {
        return;
    }
    const { requestId } = details;
    const record = { decision: 'pending', payload: entry.payload, chunks: [], prefixed: false };
    pendingWorkers.set(requestId, record);
    const flush = ( ) => {
        if ( record.decision === 'patch' && record.prefixed === false ) {
            record.prefixed = true;
            filter.write(encoder.encode(record.payload));
        }
        for ( const chunk of record.chunks ) { filter.write(chunk); }
        record.chunks.length = 0;
    };
    record.flush = flush;
    filter.ondata = ev => {
        try {
            if ( record.decision === 'pending' ) {
                record.chunks.push(new Uint8Array(ev.data));
                return;
            }
            flush();
            filter.write(ev.data);
        } catch {
            try { filter.disconnect(); } catch { }
            pendingWorkers.delete(requestId);
        }
    };
    filter.onstop = ( ) => {
        try {
            if ( record.decision === 'pending' ) { record.decision = 'pass'; }
            flush();
            filter.close();
        } catch {
            try { filter.disconnect(); } catch { }
        } finally {
            pendingWorkers.delete(requestId);
        }
    };
    filter.onerror = ( ) => {
        record.chunks.length = 0;
        pendingWorkers.delete(requestId);
    };
}

function classifyWorker(details) {
    const record = pendingWorkers.get(details.requestId);
    if ( record === undefined ) { return; }
    const dest = getHeader(details.requestHeaders, 'Sec-Fetch-Dest').toLowerCase();
    record.decision = reWorkerDest.test(dest) ? 'patch' : 'pass';
}

/******************************************************************************/

function onBeforeSendHeaders(details) {
    classifyWorker(details);
    if ( state.ua === false ) { return; }
    const entry = lookup(hostnameFromURI(documentURL(details)));
    if ( entry === null || entry.ua === null ) { return; }
    const { requestHeaders } = details;
    if ( Array.isArray(requestHeaders) === false ) { return; }
    const profile = entry.ua;
    // Captcha and login pages, and requests to them, keep the real header
    const docURL = documentURL(details);
    if ( isProtectedUrl(details.url, profile.protect) ) { return; }
    if ( isProtectedUrl(docURL, profile.protect) ) { return; }
    // Same as scriptlets: nothing when uBO is turned off for the site
    if ( µb.isTrustedSite(docURL) ) { return; }
    setHeader(requestHeaders, 'User-Agent', profile.ua);
    if ( profile.headers !== null && details.url.startsWith('https:') ) {
        for ( const [ name, value ] of Object.entries(profile.headers) ) {
            setHeader(requestHeaders, name, value);
        }
    }
    return { requestHeaders };
}

// Called from traffic.js, with the response headers of every response.
// Returns true if headers were modified.
function fixLocation(details, responseHeaders) {
    if ( state.intent === false ) { return false; }
    const { statusCode } = details;
    if ( statusCode < 300 || statusCode >= 400 ) { return false; }
    for ( const header of responseHeaders ) {
        if ( header.name.toLowerCase() !== 'location' ) { continue; }
        if ( reIntent.test(header.value || '') === false ) { return false; }
        // The site issuing the redirect, else the document which caused it
        const mode = lookup(hostnameFromURI(details.url))?.intent ||
            lookup(hostnameFromURI(documentURL(details)))?.intent || '';
        if ( mode === '' ) { return false; }
        const fixed = parseIntentUrl(header.value, mode === 'any');
        if ( fixed === '' ) { return false; }
        header.value = fixed;
        return true;
    }
    return false;
}

// Fallback for navigations to `intent://` URLs which are not HTTP redirects.
function onTabUpdated(tabId, changeInfo) {
    const { url } = changeInfo;
    if ( typeof url !== 'string' ) { return; }
    if ( /^https?:/i.test(url) ) {
        tabHostnames.set(tabId, hostnameFromURI(url));
        return;
    }
    if ( state.intent === false || reIntent.test(url) === false ) { return; }
    const target = url.replace(/^\s*intent:\/\//i, 'http://');
    let mode = lookup(tabHostnames.get(tabId) || '')?.intent || '';
    if ( mode === '' ) { mode = lookup(hostnameFromURI(target))?.intent || ''; }
    if ( mode === '' ) { return; }
    const fixed = parseIntentUrl(url, mode === 'any');
    if ( fixed === '' ) { return; }
    browser.tabs.update(tabId, { url: fixed });
}

/******************************************************************************/

function update() {
    const engine = scriptletFilteringEngine;
    state.ua = engine.hasName('ua');
    state.geo = engine.hasName('geo');
    state.intent = engine.hasName('intent-fix');
    cache.clear();
    const needed = state.ua || state.geo;
    if ( needed && state.listening === false ) {
        state.listening = true;
        const urls = [ 'http://*/*', 'https://*/*' ];
        vAPI.net.addListener('onBeforeSendHeaders', onBeforeSendHeaders, {
            urls: urls.slice(),
        }, [ 'blocking', 'requestHeaders' ]);
        if ( typeof browser.webRequest?.filterResponseData === 'function' ) {
            vAPI.net.addListener('onBeforeRequest', onBeforeRequest, {
                urls: urls.slice(),
                types: [ 'script' ],
            }, [ 'blocking' ]);
        }
    } else if ( needed === false && state.listening ) {
        state.listening = false;
        vAPI.net.removeListener('onBeforeSendHeaders', onBeforeSendHeaders);
        vAPI.net.removeListener('onBeforeRequest', onBeforeRequest);
    }
}

function start() {
    if ( state.started ) { return; }
    state.started = true;
    update();
    onBroadcast(msg => {
        if ( msg.what !== 'filteringBehaviorChanged' ) { return; }
        update();
    });
    try {
        browser.tabs.onUpdated.addListener(onTabUpdated, { properties: [ 'url' ] });
        browser.tabs.onRemoved.addListener(tabId => { tabHostnames.delete(tabId); });
    } catch {
    }
}

/******************************************************************************/

export default { start, fixLocation };
""")

apply(
    'net: scriptlet engine lookup',
    'src/js/scriptlet-filtering-core.js',
    'hasName(name)',
    [(
        "    toSelfie() {\n        return this.scriptletDB.toSelfie();\n    }\n",
        r"""    // Fork (uBlockOrigin Define): lookup used by define-net.js.
    // Returns, for each `+js(<name>, ...)` filter which applies to `hostname`
    // and is not excepted, the array of arguments which follow the name.
    lookup(name, hostname, domain, url) {
        if ( this.scriptletDB.size === 0 ) { return []; }
        const all = new Set();
        this.scriptletDB.retrieveSpecifics(all, hostname);
        const entity = entityFromHostname(hostname, domain);
        this.scriptletDB.retrieveSpecifics(all, entity);
        this.scriptletDB.retrieveSpecificsByRegex(all, hostname, url);
        this.scriptletDB.retrieveGenerics(all);
        if ( all.size === 0 || all.has('-[]') ) { return []; }
        const out = [];
        for ( const s of all ) {
            if ( s.charCodeAt(0) !== 0x2B /* + */ ) { continue; }
            if ( all.has(`-${s.slice(1)}`) ) { continue; }
            let args;
            try { args = JSON.parse(s.slice(1)); } catch { continue; }
            if ( Array.isArray(args) === false || args[0] !== name ) { continue; }
            out.push(args.slice(1));
        }
        return out;
    }

    // Fork: is there at least one `+js(<name>, ...)` filter, anywhere?
    hasName(name) {
        const prefix = `+["${name}"`;
        for ( const s of this.scriptletDB.toSelfie().strSlots ) {
            if ( s.startsWith(prefix) ) { return true; }
        }
        return false;
    }

""" + "    toSelfie() {\n        return this.scriptletDB.toSelfie();\n    }\n",
    )],
)

apply(
    'net: traffic.js hooks',
    'src/js/traffic.js',
    'defineNet',
    [
        (
            "import htmlFilteringEngine from './html-filtering.js';\n",
            "import defineNet from './define-net.js';\nimport htmlFilteringEngine from './html-filtering.js';\n",
        ),
        (
            "    if ( httpheaderFilteringEngine.apply(fctxt, responseHeaders) === true ) {\n        modifiedHeaders = true;\n    }\n",
            "    if ( httpheaderFilteringEngine.apply(fctxt, responseHeaders) === true ) {\n        modifiedHeaders = true;\n    }\n"
            "    if ( defineNet.fixLocation(details, responseHeaders) === true ) {\n        modifiedHeaders = true;\n    }\n",
        ),
        (
            "        onResponseStarted.start();\n        requestHeadersManager.start();\n",
            "        onResponseStarted.start();\n        requestHeadersManager.start();\n        defineNet.start();\n",
        ),
    ],
)


node = shutil.which('node')
if node:
    with tempfile.TemporaryDirectory() as tmp:
        for rel in TOUCHED_JS:
            probe = pathlib.Path(tmp) / (pathlib.Path(rel).stem + '.mjs')
            shutil.copyfile(ROOT / rel, probe)
            result = subprocess.run([node, '--check', str(probe)], capture_output=True, text=True)
            if result.returncode != 0:
                fail('syntax check', f"{rel}\n{result.stderr.strip()}")
            print(f"OK   [syntax {rel}]")

print("\nAll patch6 changes applied.")
