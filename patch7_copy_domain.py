import re
import shutil
import subprocess
import sys
import tempfile
import pathlib

ROOT = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else pathlib.Path(__file__).parent
TOUCHED_JS = []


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


HTML_OLD = '<div id="hostname"><span></span>&shy;<span>&nbsp;</span></div>'
HTML_NEW = (
    '<div id="hostname"><span></span>&shy;<span>&nbsp;</span>'
    '<span id="copyHostname" role="button" tabindex="0" title="Copy domain">'
    '<span class="fa-icon">files-o</span><span class="fa-icon">check</span>'
    '</span></div>'
)

apply(
    'copy domain: HTML',
    'src/popup-fenix.html',
    'id="copyHostname"',
    [(HTML_OLD, HTML_NEW)],
)

CSS = r"""
#hostname {
    cursor: pointer;
    -webkit-tap-highlight-color: transparent;
    }
#hostname > #copyHostname {
    align-items: center;
    color: var(--ink-3);
    display: inline-flex;
    fill: var(--ink-3);
    font-weight: normal;
    margin-inline-start: 0.35em;
    padding: 0 0.4em;
    vertical-align: middle;
    word-break: normal;
    }
#hostname > #copyHostname.hide {
    display: none;
    }
#hostname > #copyHostname > .fa-icon:last-child,
#hostname > #copyHostname.copied > .fa-icon:first-child {
    display: none;
    }
#hostname > #copyHostname.copied {
    color: var(--popup-power-ink);
    fill: var(--popup-power-ink);
    }
#hostname > #copyHostname.copied > .fa-icon:last-child {
    display: inline-flex;
    }
"""

apply(
    'copy domain: CSS',
    'src/css/popup-fenix.css',
    '#copyHostname',
    [],
    append=CSS,
)

JS_RENDER_OLD = "    const canPick = popupData.canElementPicker && isTrustedSite !== true;\n"
JS_RENDER_NEW = (
    "    dom.cl.toggle('#copyHostname', 'hide', !popupData.pageDomain);\n\n"
    + JS_RENDER_OLD
)

JS_HANDLER_OLD = "dom.on('#switch', 'click', toggleTrustSwitch);\n"
JS_HANDLER_NEW = r"""const copyText = async function(text) {
    try {
        await navigator.clipboard.writeText(text);
        return true;
    } catch {
    }
    const textarea = document.createElement('textarea');
    textarea.value = text;
    textarea.setAttribute('readonly', '');
    textarea.style.cssText = 'position:fixed;top:0;left:0;opacity:0;';
    document.body.appendChild(textarea);
    textarea.select();
    let copied = false;
    try {
        copied = document.execCommand('copy');
    } catch {
    }
    textarea.remove();
    return copied;
};

let copyHostnameTimer;
const copyHostname = async function(ev) {
    ev.preventDefault();
    const { pageDomain } = popupData;
    if ( typeof pageDomain !== 'string' || pageDomain === '' ) { return; }
    const text = safePunycodeToUnicode(pageDomain.replace(/^www\./i, ''));
    if ( await copyText(text) !== true ) { return; }
    dom.cl.add('#copyHostname', 'copied');
    self.clearTimeout(copyHostnameTimer);
    copyHostnameTimer = self.setTimeout(( ) => {
        dom.cl.remove('#copyHostname', 'copied');
    }, 1200);
};

dom.on('#hostname', 'click', copyHostname);
dom.on('#copyHostname', 'keydown', ev => {
    if ( ev.key === 'Enter' || ev.key === ' ' ) { copyHostname(ev); }
});

""" + JS_HANDLER_OLD

apply(
    'copy domain: JS',
    'src/js/popup-fenix.js',
    'copyHostname',
    [
        (JS_RENDER_OLD, JS_RENDER_NEW),
        (JS_HANDLER_OLD, JS_HANDLER_NEW),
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

print("\nAll patch7 changes applied.")
