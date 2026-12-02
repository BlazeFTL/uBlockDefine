import re
import shutil
import subprocess
import sys
import tempfile
import pathlib

ROOT = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else pathlib.Path(__file__).parent
TOUCHED_JS = []

# Run order: apply_patches.py, patch.py, patch2.py.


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


STATIC_JS = 'src/js/codemirror/ubo-static-filtering.js'

# ---------------------------------------------------------------------------
# 1. About page: show fork name + version.
# ---------------------------------------------------------------------------

apply(
    'about fork name',
    'src/js/about.js',
    "'uBlockOrigin Define '",
    [(
        "dom.text('#aboutNameVer', appData.name + ' ' + appData.version);",
        "dom.text('#aboutNameVer', 'uBlockOrigin Define ' + appData.version);",
    )],
)

# Also visible in the browser's add-on manager.
apply(
    'manifest fork name',
    'platform/firefox/manifest.json',
    '"name": "uBlockOrigin Define"',
    [('"name": "uBlock Origin",', '"name": "uBlockOrigin Define",')],
)

# ---------------------------------------------------------------------------
# 2. !#Collapse macro: fold helper + label widget.
# ---------------------------------------------------------------------------

COLLAPSE_HELPERS = r"""// Collapse macro: `!#Collapse`, `!#Col` or `!#Collapsed`, optionally followed
// by a label. The lines right below it, up to the next empty line, can be
// folded like an `!#if` block. A folded block shows the typed label, or else
// the domain found in the first `!` comment (or filter) of the block.

const reCollapseMacro = /^[ \t]*!#col(?:lapsed?)?(?![\w-])(?:[ \t]+(.*?))?[ \t]*$/i;
const reCollapseUrlHost = /\bhttps?:\/\/(?:www\.)?([^\/\s:?#]+)/i;
const reCollapseFilterHost = /^~?(?:\|\|)?((?:[a-z0-9][a-z0-9-]*\.)+(?:\*|[a-z0-9-]+))(?=[,#$^|\/:]|$)/i;

const collapseBodyRange = (cm, startLineNo) => {
    const lastLineNo = cm.lastLine();
    let endLineNo = startLineNo;
    while ( endLineNo < lastLineNo ) {
        if ( cm.getLine(endLineNo + 1).trim() === '' ) { break; }
        endLineNo += 1;
    }
    if ( endLineNo === startLineNo ) { return; }
    return {
        from: CodeMirror.Pos(startLineNo, cm.getLine(startLineNo).length),
        to: CodeMirror.Pos(endLineNo, cm.getLine(endLineNo).length),
    };
};

const collapseAutoLabel = (cm, startLineNo) => {
    const range = collapseBodyRange(cm, startLineNo);
    if ( range === undefined ) { return ''; }
    let fallback = '';
    for ( let lineNo = startLineNo + 1; lineNo <= range.to.line; lineNo++ ) {
        const text = cm.getLine(lineNo).trim();
        if ( text.startsWith('!') ) {
            const match = reCollapseUrlHost.exec(text);
            if ( match !== null ) { return match[1]; }
        } else if ( fallback === '' ) {
            const match = reCollapseFilterHost.exec(text);
            if ( match !== null ) { fallback = match[1]; }
        }
    }
    return fallback || `${range.to.line - startLineNo} lines`;
};

const makeFoldWidget = (cm, from) => {
    const widget = document.createElement('span');
    widget.className = 'CodeMirror-foldmarker';
    const match = reCollapseMacro.exec(cm.getLine(from.line));
    if ( match === null ) {
        widget.textContent = '\u00A0\u22EF\u00A0';
        return widget;
    }
    let label = (match[1] || '') === ''
        ? collapseAutoLabel(cm, from.line)
        : '';
    if ( label === '' ) {
        const range = collapseBodyRange(cm, from.line);
        const count = range !== undefined ? range.to.line - from.line : 0;
        label = `${count} ${count === 1 ? 'line' : 'lines'}`;
    }
    widget.textContent = `\u00A0(${label})\u00A0`;
    return widget;
};

// Folded `!#if` block: the hosts found in the block's `! https://...`
// comments are shown after `!#endif`, e.g. `!#endif(arolinks.com+vplink.com)`.
// The text is generated CSS content (data-label), never a DOM text node.

const reEndifLabelSkip = /^!\s*[<>]{8}\s/;

const endifLabelFor = (cm, startLineNo, endLineNo) => {
    const hosts = [];
    for ( let lineNo = startLineNo + 1; lineNo < endLineNo; lineNo++ ) {
        const text = cm.getLine(lineNo).trim();
        if ( text.startsWith('!') === false ) { continue; }
        if ( text.startsWith('!#') ) { continue; }
        if ( reEndifLabelSkip.test(text) ) { continue; }
        const match = reCollapseUrlHost.exec(text);
        if ( match === null ) { continue; }
        if ( hosts.includes(match[1]) ) { continue; }
        hosts.push(match[1]);
    }
    return hosts.join('+');
};

const addEndifLabel = (cm, from, to) => {
    if ( !from || !to || to.line <= from.line ) { return; }
    if ( /^\s*!#if\b/.test(cm.getLine(from.line)) === false ) { return; }
    const endText = cm.getLine(to.line);
    if ( !endText ) { return; }
    const label = endifLabelFor(cm, from.line, to.line);
    if ( label === '' ) { return; }
    let foldMark = null;
    for ( const mark of cm.findMarksAt(from) ) {
        if ( mark.__isFold !== true ) { continue; }
        const range = mark.find();
        if ( range && range.from.line === from.line ) { foldMark = mark; break; }
    }
    if ( foldMark === null ) { return; }
    const labelMark = cm.markText(
        CodeMirror.Pos(to.line, 0),
        CodeMirror.Pos(to.line, endText.length),
        { endStyle: 'ubo-endif-label', attributes: { 'data-label': `(${label})` } }
    );
    foldMark.on('clear', ( ) => { labelMark.clear(); });
};

"""

FOLD_HELPER_HEAD = "CodeMirror.registerHelper('fold', 'ubo-static-filtering', (( ) => {"

FOLD_HELPER_OLD = """        if ( startLine.startsWith('!#include ') ) {
            return foldInclude(startLineNo, startLine, cm);
        }
"""

FOLD_HELPER_NEW = FOLD_HELPER_OLD + """        if ( reCollapseMacro.test(startLine) ) {
            return collapseBodyRange(cm, startLineNo);
        }
"""

apply(
    'collapse helpers',
    STATIC_JS,
    'const reCollapseMacro',
    [
        (FOLD_HELPER_HEAD, COLLAPSE_HELPERS + FOLD_HELPER_HEAD),
        (FOLD_HELPER_OLD, FOLD_HELPER_NEW),
    ],
)

# ---------------------------------------------------------------------------
# 3. !#Collapse macro: gutter marker, fold range, fold events.
# ---------------------------------------------------------------------------

_static_text = (ROOT / STATIC_JS).read_text(encoding='utf-8')
if '<span class="CodeMirror-lintmarker"' in _static_text:
    COLLAPSE_TEMPLATE = """        'collapse-start': {
            node: null,
            html: [
                '<span class="CodeMirror-lintmarker" data-lint="collapse" data-fold="start" data-state="">',
                  '<svg viewBox="0 0 100 100">',
                    '<polygon points="0,0 100,0 50,100" />',
                  '</svg>',
                '</span>',
            ],
        },
"""
else:
    COLLAPSE_TEMPLATE = """        'collapse-start': {
            node: null,
            html: [
                '<div class="CodeMirror-lintmarker" data-lint="collapse" data-fold="start" data-state="">&nbsp;',
                  '<svg viewBox="0 0 100 100">',
                    '<polygon points="0,0 100,0 50,100" />',
                  '</svg>',
                '</div>',
            ],
        },
"""

TEMPLATES_HEAD = """    const markerTemplates = {
        'error': {"""

DETAILS_OLD = """        if ( astParser.astTypeFlavor !== sfp.AST_TYPE_COMMENT_PREPARSER ) {
            if ( astParser.raw.startsWith('! <<<<<<<< ') === false ) { return; }
"""

DETAILS_NEW = """        if ( astParser.astTypeFlavor !== sfp.AST_TYPE_COMMENT_PREPARSER ) {
            if ( reCollapseMacro.test(astParser.raw) ) {
                return { lint: 'collapse-start' };
            }
            if ( astParser.raw.startsWith('! <<<<<<<< ') === false ) { return; }
"""

RANGE_OLD = """        if ( marker.dataset.fold === undefined ) { return; }
        const foldName = marker.dataset.lint;
"""

RANGE_NEW = """        if ( marker.dataset.fold === undefined ) { return; }
        if ( marker.dataset.lint === 'collapse' ) {
            return collapseBodyRange(cm, lineNo);
        }
        const foldName = marker.dataset.lint;
"""

CLICK_OLD = r"""                widget: '\u00A0\u22EF\u00A0',
"""

CLICK_NEW = """                widget: from => makeFoldWidget(cm, from),
"""

EVENTS_OLD = """        cm.on('fold', function(cm, from) {
            const doc = cm.getDoc();
            const lineHandle = doc.getLineHandle(from.line);
            const marker = extractMarker(lineHandle);
            dom.cl.add(marker, 'folded');
        });
        cm.on('unfold', function(cm, from) {
            const doc = cm.getDoc();
            const lineHandle = doc.getLineHandle(from.line);
            const marker = extractMarker(lineHandle);
            dom.cl.remove(marker, 'folded');
        });
"""

EVENTS_NEW = """        cm.setOption('foldOptions', {
            widget: from => makeFoldWidget(cm, from),
        });
        cm.on('fold', function(cm, from, to) {
            const lineHandle = cm.getDoc().getLineHandle(from.line);
            const marker = lineHandle ? extractMarker(lineHandle) : null;
            if ( marker !== null ) { dom.cl.add(marker, 'folded'); }
            addEndifLabel(cm, from, to);
        });
        cm.on('unfold', function(cm, from) {
            const lineHandle = cm.getDoc().getLineHandle(from.line);
            const marker = lineHandle ? extractMarker(lineHandle) : null;
            if ( marker !== null ) { dom.cl.remove(marker, 'folded'); }
        });
"""

apply(
    'collapse linter marker',
    STATIC_JS,
    "lint: 'collapse-start'",
    [
        (TEMPLATES_HEAD, TEMPLATES_HEAD.replace("{\n        'error': {", "{\n" + COLLAPSE_TEMPLATE + "        'error': {")),
        (DETAILS_OLD, DETAILS_NEW),
        (RANGE_OLD, RANGE_NEW),
        (CLICK_OLD, CLICK_NEW),
        (EVENTS_OLD, EVENTS_NEW),
    ],
)

# ---------------------------------------------------------------------------
# 3b. !#Collapse line drawn like other directives (red, bold); folded `!#if`
#     blocks get a green `(host+host)` label after `!#endif`.
# ---------------------------------------------------------------------------

apply(
    'collapse directive color',
    STATIC_JS,
    'reCollapseMacro.test(stream.string)',
    [(
        """            if ( stream.sol() ) {
                state.astParser.parse(stream.string);
""",
        """            if ( stream.sol() ) {
                state.astParser.parse(stream.string);
                if ( reCollapseMacro.test(stream.string) ) {
                    stream.skipToEnd();
                    return 'directive';
                }
""",
    )],
)

apply(
    'endif label css',
    'src/css/codemirror.css',
    '.ubo-endif-label::after',
    [],
    append="""
.CodeMirror .ubo-endif-label::after {
    color: var(--cm-positive);
    content: attr(data-label);
    font-family: sans-serif;
    font-weight: bold;
    }
""",
)

# ---------------------------------------------------------------------------
# 4. Fold memory (!#if and !#Collapse) + unfold while searching.
# ---------------------------------------------------------------------------

FOLD_MEMORY = r"""
/******************************************************************************/

// Fold memory: remember which `!#if` and `!#Collapse` blocks are folded
// across sessions. While a search is active everything is unfolded, and the
// remembered state is put back once the search ends.
// A block is identified by its first two lines plus its rank among identical
// blocks. `!#Collapse` blocks never seen before start folded, `!#if` blocks
// start unfolded.

{
    const hashString = s => {
        let h = 0x811c9dc5;
        for ( let i = 0; i < s.length; i++ ) {
            h ^= s.charCodeAt(i);
            h = Math.imul(h, 0x01000193);
        }
        return (h >>> 0).toString(36);
    };

    const classify = text => {
        if ( text.startsWith('!#if ') ) { return 'if'; }
        return reCollapseMacro.test(text) ? 'collapse' : '';
    };

    const collectBlocks = cm => {
        const blocks = [];
        const seen = new Map();
        const lastLineNo = cm.lastLine();
        cm.getDoc().eachLine(lineHandle => {
            const text = lineHandle.text;
            const kind = classify(text);
            if ( kind === '' ) { return; }
            const lineNo = lineHandle.lineNo();
            const next = lineNo < lastLineNo ? cm.getLine(lineNo + 1) : '';
            const base = `${kind}\n${text.trim()}\n${next.trim()}`;
            const rank = seen.get(base) || 0;
            seen.set(base, rank + 1);
            blocks.push({ lineNo, kind, key: `${hashString(base)}.${rank}` });
        });
        return blocks;
    };

    const foldMarkAt = (cm, lineNo) => {
        const pos = CodeMirror.Pos(lineNo, cm.getLine(lineNo).length);
        for ( const mark of cm.findMarksAt(pos) ) {
            if ( mark.__isFold !== true ) { continue; }
            const range = mark.find();
            if ( range && range.from.line === lineNo ) { return mark; }
        }
        return null;
    };

    const takeSnapshot = cm => {
        const snap = {};
        for ( const { lineNo, key } of collectBlocks(cm) ) {
            snap[key] = foldMarkAt(cm, lineNo) !== null ? 1 : 0;
        }
        return snap;
    };

    const unfoldAll = cm => {
        cm.operation(( ) => {
            for ( const mark of cm.getAllMarks() ) {
                if ( mark.__isFold === true ) { mark.clear(); }
            }
        });
    };

    const applySnapshot = (cm, snap) => {
        const info = cm.getScrollInfo();
        const topLine = cm.lineAtHeight(info.top, 'local');
        const topOffset = info.top - cm.heightAtLine(topLine, 'local');
        cm.operation(( ) => {
            for ( const { lineNo, kind, key } of collectBlocks(cm) ) {
                const wanted = snap[key] !== undefined
                    ? snap[key] === 1
                    : kind === 'collapse';
                const mark = foldMarkAt(cm, lineNo);
                if ( wanted === (mark !== null) ) { continue; }
                if ( mark !== null ) {
                    mark.clear();
                } else {
                    cm.foldCode(lineNo, {
                        rangeFinder: CodeMirror.fold['ubo-static-filtering'],
                    }, 'fold');
                }
            }
        });
        // Keep the same content under the viewport top.
        cm.scrollTo(null, Math.max(0, cm.heightAtLine(topLine, 'local') + topOffset));
        // Never leave the cursor inside hidden text.
        const cursor = cm.getCursor();
        for ( const mark of cm.findMarksAt(cursor) ) {
            if ( mark.__isFold !== true ) { continue; }
            const range = mark.find();
            if ( range && cursor.line > range.from.line ) {
                cm.setCursor(range.from);
                break;
            }
        }
    };

    CodeMirror.defineExtension('uboRememberFolds', function(storageKey) {
        const cm = this;
        let saved = null;
        let pendingRestore = true;
        let linterReady = false;
        let searching = false;
        let beforeSearch = null;

        const persist = ( ) => {
            saved = takeSnapshot(cm);
            vAPI.localStorage.setItem(storageKey, JSON.stringify(saved));
        };

        const saveTimer = vAPI.defer.create(( ) => {
            if ( searching || pendingRestore ) { return; }
            persist();
        });

        const scheduleSave = ( ) => {
            if ( searching || pendingRestore ) { return; }
            saveTimer.offon(503);
        };

        // Restore once the stored state is loaded and the linter has built
        // the gutter markers for the current content.
        const tryRestore = ( ) => {
            if ( pendingRestore === false ) { return; }
            if ( linterReady === false || saved === null ) { return; }
            pendingRestore = false;
            if ( searching ) { return; }
            applySnapshot(cm, saved);
            scheduleSave();
        };

        vAPI.localStorage.getItemAsync(storageKey).then(raw => {
            let snap;
            try {
                snap = typeof raw === 'string' ? JSON.parse(raw) : raw;
            } catch {
            }
            saved = snap instanceof Object ? snap : {};
            tryRestore();
        }).catch(( ) => {
            saved = {};
            tryRestore();
        });

        // The whole content is being replaced (reload from storage, revert,
        // trust toggle): folds are lost, so remember them and restore later.
        cm.on('beforeChange', (cm, change) => {
            const whole = change.origin === 'setValue' || (
                change.from.line === 0 && change.from.ch === 0 &&
                change.to.line > change.from.line &&
                change.to.line >= cm.lastLine()
            );
            if ( whole === false ) { return; }
            if ( searching === false && pendingRestore === false ) {
                persist();
            }
            saveTimer.off();
            pendingRestore = true;
            linterReady = false;
        });

        cm.on('fold', scheduleSave);
        cm.on('unfold', scheduleSave);
        cm.on('changes', scheduleSave);

        cm.on('linterDone', ( ) => {
            linterReady = true;
            tryRestore();
        });

        cm.on('searchstart', ( ) => {
            if ( searching === false ) {
                beforeSearch = pendingRestore ? (saved || {}) : takeSnapshot(cm);
                saveTimer.off();
                searching = true;
            }
            unfoldAll(cm);
        });

        cm.on('searchend', ( ) => {
            if ( searching === false ) { return; }
            searching = false;
            const snap = beforeSearch || {};
            beforeSearch = null;
            if ( pendingRestore ) { return; }
            applySnapshot(cm, snap);
        });
    });
}
"""

apply(
    'fold memory',
    STATIC_JS,
    'uboRememberFolds',
    [],
    append=FOLD_MEMORY,
)

apply(
    'fold memory enable in My filters',
    'src/js/1p-filters.js',
    'uboRememberFolds',
    [(
        'uBlockDashboard.patchCodeMirrorEditor(cmEditor);',
        "uBlockDashboard.patchCodeMirrorEditor(cmEditor);\ncmEditor.uboRememberFolds('myFiltersFolds');",
    )],
)

apply(
    'search signals',
    'src/js/codemirror/search.js',
    "CodeMirror.signal(cm, 'searchstart')",
    [
        (
            "    const startSearch = function(cm, state) {\n",
            "    const startSearch = function(cm, state) {\n        CodeMirror.signal(cm, 'searchstart');\n",
        ),
        (
            "            state.lines = [];\n            if ( state.overlay !== undefined ) {\n                cm.removeOverlay(state.overlay);\n                state.overlay = undefined;\n            }",
            "            state.lines = [];\n            CodeMirror.signal(cm, 'searchend');\n            if ( state.overlay !== undefined ) {\n                cm.removeOverlay(state.overlay);\n                state.overlay = undefined;\n            }",
        ),
    ],
)

# ---------------------------------------------------------------------------
# 5. Gboard cut / delete of selected lines: lines vanish, then come back.
# ---------------------------------------------------------------------------
# Why: when an IME removes or replaces a selection, Gecko edits the editable
# DOM itself. For whole lines or several lines CodeMirror 5 cannot map that DOM
# change back to the document (pollContent), falls back to redrawing from the
# unchanged document and the lines return. Fix: apply such edits to the
# document directly, then redraw from it. Cancelable `beforeinput` events are
# handled before Gecko touches the DOM; composition based edits are handled at
# `compositionend`.

CM_JS = 'src/lib/codemirror/lib/codemirror.js'

IME_EDIT_JS = r"""  // IME selection edit: apply IME deletions and multi-line replacements to the
  // document instead of reading the natively edited DOM.
  CodeMirror.defineInitHook(function (cm) {
    if (cm.options.inputStyle !== "contenteditable") { return }
    var input = cm.display.input, div = input.div, composition = null;

    function captureSelection() {
      if (cm.isReadOnly()) { return null }
      input.pollSelection();
      var ranges = cm.listSelections();
      if (ranges.length !== 1 || ranges[0].empty()) { return null }
      var from = ranges[0].from(), to = ranges[0].to();
      return {from: from, to: to, text: cm.getRange(from, to), multi: from.line !== to.line}
    }

    function applyEdit(sel, text, origin) {
      if (cm.getRange(sel.from, sel.to) !== sel.text) { return false }
      clearTimeout(input.readDOMTimeout);
      input.readDOMTimeout = null;
      input.composing = null;
      cm.operation(function () {
        cm.replaceRange(text, sel.from, sel.to, origin);
        cm.refresh();
      });
      return true
    }

    div.addEventListener("beforeinput", function (e) {
      if (e.isComposing || !e.cancelable) { return }
      var type = e.inputType || "";
      var isDelete = /^delete(?!ByDrag)/.test(type);
      if (!isDelete && type !== "insertText") { return }
      if (!isDelete && typeof e.data !== "string") { return }
      var sel = captureSelection();
      if (!sel || (!isDelete && !sel.multi)) { return }
      var origin = type === "deleteByCut" ? "cut" : isDelete ? "+delete" : "+input";
      if (applyEdit(sel, isDelete ? "" : e.data, origin)) { e.preventDefault(); }
    });

    div.addEventListener("compositionstart", function () {
      composition = captureSelection();
    }, true);

    div.addEventListener("compositionend", function (e) {
      var sel = composition;
      composition = null;
      if (!sel) { return }
      var text = e.data || "";
      if (text !== "" && !sel.multi) { return }
      applyEdit(sel, text, text === "" ? "+delete" : "+input");
    });
  });

"""

apply(
    'cm5 ime selection edit',
    CM_JS,
    'IME selection edit',
    [(
        re.compile(r'\n  CodeMirror\.version = '),
        lambda m: '\n' + IME_EDIT_JS + '  CodeMirror.version = ',
    )],
)

# ---------------------------------------------------------------------------
# 6. Gboard delete / cut of selected lines, fallback for plain `input` events.
# ---------------------------------------------------------------------------
# Some IME deletions reach the page only as non cancelable `input` events, after
# Gecko already edited the DOM, so the `beforeinput` handler above never runs.
# Remember the current selection; when such a deletion shows up, apply it to the
# document and redraw from it before CodeMirror tries to read the broken DOM.

IME_INPUT_JS = r"""  // IME input fallback: native deletions of a selection that were not caught
  // by `beforeinput` are applied to the document.
  CodeMirror.defineInitHook(function (cm) {
    if (cm.options.inputStyle !== "contenteditable") { return }
    var input = cm.display.input, div = input.div, last = null;

    cm.on("cursorActivity", function () {
      var ranges = cm.listSelections();
      if (cm.isReadOnly() || ranges.length !== 1 || ranges[0].empty()) { last = null; return }
      var from = ranges[0].from(), to = ranges[0].to();
      last = {from: from, to: to, text: cm.getRange(from, to)};
    });

    div.addEventListener("input", function (e) {
      var sel = last;
      if (!sel || e.isComposing) { return }
      var type = e.inputType || "";
      if (!/^delete(?!ByDrag)/.test(type)) { return }
      last = null;
      if (cm.getRange(sel.from, sel.to) !== sel.text) { return }
      clearTimeout(input.readDOMTimeout);
      input.readDOMTimeout = null;
      input.composing = null;
      cm.operation(function () {
        cm.replaceRange("", sel.from, sel.to, type === "deleteByCut" ? "cut" : "+delete");
        cm.refresh();
      });
    });
  });

"""

apply(
    'cm5 ime input fallback',
    CM_JS,
    'IME input fallback',
    [(
        re.compile(r'\n  CodeMirror\.version = '),
        lambda m: '\n' + IME_INPUT_JS + '  CodeMirror.version = ',
    )],
)

# ---------------------------------------------------------------------------
# 7. Keep the top bars in view.
# ---------------------------------------------------------------------------
# Why: to reveal the caret while typing, Gecko scrolls every scrollable
# ancestor, the pane body and the dashboard shell included. That pushed the
# tabs, the buttons and the search bar out of view. The editor is the only
# thing that should scroll. The header is pinned, the editor gets a definite
# height, and any scroll applied to the page itself is undone. On short
# screens (landscape) the pane body may still scroll.

apply(
    'my filters page lock css',
    'src/css/1p-filters.css',
    'page never scrolls',
    [],
    append="""
/* My filters: the page never scrolls, only the editor does. */
.body {
    background-color: var(--surface-0);
    position: sticky;
    top: 0;
    z-index: 5;
    }
#userFilters {
    flex: 1 1 0%;
    }
.CodeMirror-scroll {
    overscroll-behavior: contain;
    }
html, body {
    overscroll-behavior: none;
    }
""",
)

apply(
    'my filters page lock js',
    'src/js/1p-filters.js',
    'lockPageScroll',
    [],
    append="""
// The page never scrolls by itself on tall screens: only the editor does.
{
    const lockPageScroll = ( ) => {
        if ( self.screen.height < 600 ) { return; }
        const root = document.scrollingElement || document.documentElement;
        if ( root.scrollTop !== 0 ) { root.scrollTop = 0; }
        if ( document.body.scrollTop !== 0 ) { document.body.scrollTop = 0; }
    };
    self.addEventListener('scroll', lockPageScroll, { passive: true });
    document.body.addEventListener('scroll', lockPageScroll, { passive: true });
}

/******************************************************************************/
""",
)

apply(
    'dashboard shell lock js',
    'src/js/dashboard.js',
    'lockShellScroll',
    [],
    append="""
// The dashboard shell never scrolls: undo what the browser applies to it
// while revealing the caret inside the pane.
{
    const lockShellScroll = ( ) => {
        const root = document.scrollingElement || document.documentElement;
        if ( root.scrollTop !== 0 || root.scrollLeft !== 0 ) { root.scrollTo(0, 0); }
        const body = document.body;
        if ( body.scrollTop !== 0 || body.scrollLeft !== 0 ) { body.scrollTo(0, 0); }
    };
    self.addEventListener('scroll', lockShellScroll, { passive: true });
    document.body.addEventListener('scroll', lockShellScroll, { passive: true });
}
""",
)

# ---------------------------------------------------------------------------
# 8. Bigger fold/unfold target in My filters.
# ---------------------------------------------------------------------------

apply(
    'fold toggle from line numbers',
    STATIC_JS,
    "gutterId !== 'CodeMirror-linenumbers'",
    [(
        """        if ( gutterId !== 'CodeMirror-lintgutter' ) { return; }
        const doc = cm.getDoc();
        const lineHandle = doc.getLineHandle(lineNo);
        const marker = extractMarker(lineHandle);
        if ( marker === null ) { return; }
""",
        """        if ( gutterId !== 'CodeMirror-lintgutter' && gutterId !== 'CodeMirror-linenumbers' ) { return; }
        const doc = cm.getDoc();
        const lineHandle = doc.getLineHandle(lineNo);
        const marker = extractMarker(lineHandle);
        if ( marker === null ) { return; }
        if ( gutterId === 'CodeMirror-linenumbers' ) {
            if ( marker.dataset.fold !== 'start' ) { return; }
            const lintGutter = cm.getGutterElement().querySelector('.CodeMirror-lintgutter');
            const touch = ev.touches && ev.touches[0] || ev.changedTouches && ev.changedTouches[0];
            const x = touch ? touch.clientX : ev.clientX;
            if ( lintGutter === null || x < lintGutter.getBoundingClientRect().left - 12 ) { return; }
        }
""",
    )],
)

apply(
    'line number tap near fold arrow does not select',
    'src/js/dashboard-common.js',
    'isFoldTap',
    [(
        """    const onGutterClicked = function(cm, line, gutter) {
        if ( gutter !== 'CodeMirror-linenumbers' ) { return; }
        grabFocusAsync(cm);
""",
        """    const isFoldTap = (cm, line, ev) => {
        const info = cm.lineInfo(line);
        const marker = info && info.gutterMarkers && info.gutterMarkers['CodeMirror-lintgutter'];
        if ( !marker || marker.dataset.fold !== 'start' ) { return false; }
        const lintGutter = cm.getGutterElement().querySelector('.CodeMirror-lintgutter');
        if ( lintGutter === null ) { return false; }
        const touch = ev.touches && ev.touches[0] || ev.changedTouches && ev.changedTouches[0];
        const x = touch ? touch.clientX : ev.clientX;
        return x >= lintGutter.getBoundingClientRect().left - 12;
    };

    const onGutterClicked = function(cm, line, gutter, ev) {
        if ( gutter !== 'CodeMirror-linenumbers' ) { return; }
        if ( isFoldTap(cm, line, ev) ) { return; }
        grabFocusAsync(cm);
""",
    )],
)

apply(
    'keyboard lift css',
    'src/css/dashboard.css',
    '--ubo-vvh',
    [],
    append="""
html, body {
    height: var(--ubo-vvh, 100svh);
    }
""",
)

apply(
    'keyboard lift shell js',
    'src/js/dashboard.js',
    '--ubo-vvh',
    [],
    append="""
{
    const vv = self.visualViewport;
    if ( vv ) {
        const root = document.documentElement;
        const updateViewportHeight = ( ) => {
            const visible = vv.height + vv.offsetTop;
            if ( vv.scale > 1.01 || self.innerHeight - visible < 150 ) {
                root.style.removeProperty('--ubo-vvh');
                return;
            }
            root.style.setProperty('--ubo-vvh', `${Math.round(visible)}px`);
        };
        vv.addEventListener('resize', updateViewportHeight);
        vv.addEventListener('scroll', updateViewportHeight);
        self.addEventListener('resize', updateViewportHeight);
        updateViewportHeight();
    }
}
""",
)

apply(
    'keyboard lift caret js',
    'src/js/1p-filters.js',
    'revealCaretTimer',
    [],
    append="""
{
    let revealCaretTimer = 0;
    self.addEventListener('resize', ( ) => {
        self.clearTimeout(revealCaretTimer);
        revealCaretTimer = self.setTimeout(( ) => {
            if ( cmEditor.hasFocus() ) { cmEditor.scrollIntoView(null, 30); }
        }, 160);
    });
}

/******************************************************************************/
""",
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

print("\nAll patch2 changes applied.")
