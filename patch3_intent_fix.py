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
# Scriptlet `intent-fix`
#
# Adds the `intent-fix` scriptlet (replaces the "Intent URL Fixer" extension):
#     example.com##+js(intent-fix)
# Page side. The redirect/tab side is in patch6_net.py.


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


create('intent-fix: scriptlet', 'src/js/resources/define-intent.js', r"""/*******************************************************************************

    uBlockOrigin Define - `intent-fix` scriptlet

    Convert Android `intent://` URLs targeting Chrome into plain web URLs.
    In pages: links, clicks and window.open(). In the background page (see
    ./define-net.js): redirect `Location` headers and tab navigations.

    Syntax: example.com##+js(intent-fix[, any])

        any     Also convert intents aimed at other apps (default: only
                intents without a package, or with package=com.android.chrome)

    Example:
        example.com##+js(intent-fix)

*/

import { proxyApplyFn } from './proxy-apply.js';
import { registerScriptlet } from './base.js';
import { safeSelf } from './safe-self.js';

/******************************************************************************/

// Shared with the background page, keep self-contained.
// Returns the web URL, or an empty string if `raw` is not a convertible intent.

export function parseIntentUrl(raw, any = false) {
    if ( typeof raw !== 'string' ) { return ''; }
    raw = raw.trim();
    if ( /^intent:\/\//i.test(raw) === false ) { return ''; }
    const pos = raw.indexOf('#Intent;');
    if ( pos === -1 ) { return ''; }
    const fragment = raw.slice(pos + 1);
    const pkg = /(?:^|;)package=([^;]+)/i.exec(fragment);
    if ( any !== true && pkg !== null && pkg[1].toLowerCase() !== 'com.android.chrome' ) {
        return '';
    }
    const sm = /(?:^|;)scheme=([^;]+)/i.exec(fragment);
    const scheme = sm !== null ? sm[1].toLowerCase() : 'https';
    try {
        const url = new URL(`http://${raw.slice(9, pos)}`);
        return `${scheme}://${url.host}${url.pathname}${url.search}`;
    } catch {
    }
    return '';
}
registerScriptlet(parseIntentUrl, {
    name: 'parse-intent-url.fn',
});

/******************************************************************************/

export function intentFix(...args) {
    const safe = safeSelf();
    const logPrefix = safe.makeLogPrefix('intent-fix', ...args);
    const any = args.includes('any');
    const reIntent = /^\s*intent:\/\//i;
    const patchLink = elem => {
        const href = elem.getAttribute('href');
        if ( typeof href !== 'string' || reIntent.test(href) === false ) { return; }
        const fixed = parseIntentUrl(href, any);
        if ( fixed === '' ) { return; }
        elem.setAttribute('href', fixed);
        elem.removeAttribute('target');
        safe.uboLog(logPrefix, `${href}\n-> ${fixed}`);
    };
    const patchTree = root => {
        if ( root.localName === 'a' ) { patchLink(root); }
        if ( root.querySelectorAll === undefined ) { return; }
        for ( const elem of root.querySelectorAll('a[href^="intent:" i]') ) {
            patchLink(elem);
        }
    };
    // Links
    let pending = [];
    let timer;
    const flush = ( ) => {
        timer = undefined;
        const nodes = pending;
        pending = [];
        for ( const node of nodes ) { patchTree(node); }
    };
    const observer = new MutationObserver(mutations => {
        for ( const mutation of mutations ) {
            if ( mutation.type === 'attributes' ) {
                if ( mutation.target.localName === 'a' ) { patchLink(mutation.target); }
                continue;
            }
            for ( const node of mutation.addedNodes ) {
                if ( node.nodeType === 1 ) { pending.push(node); }
            }
        }
        if ( pending.length !== 0 && timer === undefined ) {
            timer = self.setTimeout(flush, 50);
        }
    });
    observer.observe(document, {
        attributeFilter: [ 'href' ],
        attributes: true,
        childList: true,
        subtree: true,
    });
    // Clicks, including those on links which were not patched yet
    document.addEventListener('click', ev => {
        const target = ev.target;
        if ( target === null || typeof target.closest !== 'function' ) { return; }
        const elem = target.closest('a[href]');
        if ( elem === null ) { return; }
        const href = elem.getAttribute('href');
        if ( reIntent.test(href) === false ) { return; }
        const fixed = parseIntentUrl(href, any);
        if ( fixed === '' ) { return; }
        ev.preventDefault();
        safe.uboLog(logPrefix, `Click: ${href}\n-> ${fixed}`);
        self.location.href = fixed;
    }, true);
    // window.open()
    proxyApplyFn('open', function open(context) {
        const url = context.callArgs[0];
        if ( typeof url === 'string' && reIntent.test(url) ) {
            const fixed = parseIntentUrl(url, any);
            if ( fixed !== '' ) {
                safe.uboLog(logPrefix, `window.open: ${url}\n-> ${fixed}`);
                context.callArgs[0] = fixed;
            }
        }
        return context.reflect();
    });
}
registerScriptlet(intentFix, {
    name: 'intent-fix.js',
    aliases: [
        'intent-url-fix.js',
    ],
    dependencies: [
        parseIntentUrl,
        proxyApplyFn,
        safeSelf,
    ],
});
""")

apply(
    'intent-fix: register scriptlet',
    'src/js/resources/scriptlets.js',
    "'./define-intent.js'",
    [(
        "import './create-html.js';\n",
        "import './create-html.js';\nimport './define-intent.js';\n",
    )],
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

print("\nAll patch3 changes applied.")
