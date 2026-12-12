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
# Scriptlet `ua`
#
# Adds the `ua` scriptlet (replaces the "User-Agent Switcher" extension):
#     example.com##+js(ua, chrome, android)
# Spoofs navigator.* in pages and Web Workers (blob: workers here). The User-Agent
# request header and other workers are in patch6_net.py.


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


create('workers: shared helpers', 'src/js/resources/define-workers.js', r"""/*******************************************************************************

    uBlockOrigin Define - Web Worker support for the `geo` and `ua` scriptlets

    Workers have their own global scope, so spoofing the page is not enough:
    sites (and bot detection) can read the time zone and the user agent from
    inside a worker.

    - Workers loaded from a URL: ./define-net.js prepends the payload to the
      worker script, in the network layer (Firefox only).
    - Workers loaded from a blob: URL: spoofWorkers() below, in the page.
    - Workers created by workers: the payload calls spoofWorkers() again.

*/

import { proxyToStringFn } from './proxy-apply.js';
import { registerScriptlet } from './base.js';

/******************************************************************************/

// Build the source code to run at the beginning of a worker.
// `fns`: functions, in dependency order. They must include spoofWorkers and
// buildWorkerPayload themselves, to cover nested workers.
// `calls`: statements to run once the functions are defined.

export function buildWorkerPayload(fns, calls) {
    const names = fns.map(a => a.name).join(',');
    return '(function(){try{' +
        'function safeSelf(){return{makeLogPrefix(){return"";},uboLog(){}};}\n' +
        fns.map(a => a.toString()).join('\n') + '\n' +
        `var __fns=[${names}],__calls=${JSON.stringify(calls)};\n` +
        calls.join(';\n') + ';\n' +
        'spoofWorkers(buildWorkerPayload(__fns,__calls));\n' +
        '}catch(e){}})();\n';
}
registerScriptlet(buildWorkerPayload, {
    name: 'build-worker-payload.fn',
});

/******************************************************************************/

// Patch workers created from blob: URLs, in the current global scope.

export function spoofWorkers(payload) {
    const URL = self.URL;
    const nativeCreate = URL?.createObjectURL;
    if ( typeof nativeCreate !== 'function' ) { return; }
    const blobs = new Map();
    const createObjectURL = {
        createObjectURL(obj) {
            const url = Reflect.apply(nativeCreate, this, [ obj ]);
            if ( obj instanceof Blob ) {
                blobs.set(url, obj);
                if ( blobs.size > 256 ) { blobs.delete(blobs.keys().next().value); }
            }
            return url;
        }
    }.createObjectURL;
    proxyToStringFn(createObjectURL, nativeCreate);
    Object.defineProperty(URL, 'createObjectURL', {
        value: createObjectURL, writable: true, configurable: true, enumerable: true,
    });
    for ( const name of [ 'Worker', 'SharedWorker' ] ) {
        const Native = self[name];
        if ( typeof Native !== 'function' ) { continue; }
        const wrapped = new Proxy(Native, {
            construct(target, args, newTarget) {
                const src = args[0];
                const key = typeof src === 'string' || src instanceof URL ? String(src) : '';
                const blob = key.startsWith('blob:') ? blobs.get(key) : undefined;
                if ( blob !== undefined ) {
                    const patched = new Blob([ payload, '\n', blob ], { type: 'text/javascript' });
                    args = args.slice();
                    args[0] = Reflect.apply(nativeCreate, URL, [ patched ]);
                }
                return Reflect.construct(target, args, newTarget);
            },
        });
        proxyToStringFn(wrapped, Native);
        Object.defineProperty(self, name, {
            value: wrapped, writable: true, configurable: true,
        });
    }
}
registerScriptlet(spoofWorkers, {
    name: 'spoof-workers.fn',
    dependencies: [
        proxyToStringFn,
    ],
});
""")
create('ua: scriptlet', 'src/js/resources/define-ua.js', r"""/*******************************************************************************

    uBlockOrigin Define - `ua` scriptlet

    Spoof the user agent of a site, both in the page (navigator.*, also in Web
    Workers) and, through ./define-net.js, in the HTTP request headers.

    Syntax: example.com##+js(ua, <token>[, <token>...])

    Tokens, in any order:
        browser     chrome, edge, firefox, safari, opera, samsung
                    (aliases: chromium, brave, vivaldi -> chrome; msedge -> edge)
        os          android, ios, ipad, windows, mac, linux
                    (aliases: mobile -> android, desktop -> windows)
        version     a number, e.g. 140 (Safari: 26.4)
        model=...   device model, Chrome on Android only
        bot         googlebot, bingbot
        UA string   a complete user agent string (quote it, it contains commas)
        protect=    host[/path] where the user agent must stay the real one,
                    in addition to the built-in captcha/login list

    Examples:
        example.com##+js(ua, chrome, android)
        example.com##+js(ua, firefox, linux, 140)
        example.com##+js(ua, safari, ios)
        example.com##+js(ua, googlebot)
        example.com##+js(ua, 'Mozilla/5.0 (Linux; Android 10; K) ... Mobile Safari/537.36')

*/

import { buildWorkerPayload, spoofWorkers } from './define-workers.js';
import { proxyToStringFn } from './proxy-apply.js';
import { registerScriptlet } from './base.js';
import { safeSelf } from './safe-self.js';

/******************************************************************************/

// Shared with the background page (define-net.js), so this function must stay
// self-contained: it is also injected as-is in pages.

export function resolveUserAgent(args = []) {
    // Default versions. Bump these, or pass a version token in the filter.
    // opera/samsung are approximations: pass a version if they matter.
    const VER = {
        chrome: 159, edge: 159, firefox: 162, safari: '27.2',
        opera: 143, samsung: 30,
    };
    const CHROMIUM_OF = { opera: 159, samsung: 140 };
    // Since iOS 26, Safari freezes the OS version found in its user agent.
    const IOS_UA = '18_6';
    const BROWSERS = {
        chrome: 'chrome', chromium: 'chrome', brave: 'chrome', vivaldi: 'chrome',
        edge: 'edge', msedge: 'edge',
        firefox: 'firefox', ff: 'firefox',
        safari: 'safari',
        opera: 'opera',
        samsung: 'samsung', 'samsung-internet': 'samsung',
    };
    const OSES = {
        android: 'android', mobile: 'android',
        ios: 'ios', iphone: 'ios', ipad: 'ipad',
        windows: 'windows', win: 'windows', desktop: 'windows',
        mac: 'mac', macos: 'mac', osx: 'mac',
        linux: 'linux',
    };
    const BOTS = {
        googlebot: 'Mozilla/5.0 (Linux; Android 6.0.1; Nexus 5X Build/MMB29P) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/W.0.0.0 Mobile Safari/537.36 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)',
        bingbot: 'Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko; compatible; bingbot/2.0; +http://www.bing.com/bingbot.htm) Chrome/W.0.0.0 Safari/537.36',
    };

    let browser = '', os = '', version = '', model = '', custom = '', bot = '';
    const protect = [];
    for ( let token of args ) {
        if ( typeof token !== 'string' ) { continue; }
        token = token.trim();
        if ( token === '' ) { continue; }
        if ( /\s/.test(token) && /[/(]/.test(token) ) { custom = token; continue; }
        const lc = token.toLowerCase();
        const kv = /^(version|v|model|protect)=(.+)$/i.exec(token);
        if ( kv !== null ) {
            const key = kv[1].toLowerCase();
            if ( key === 'model' ) { model = kv[2].trim(); }
            else if ( key === 'protect' ) { protect.push(kv[2].trim().toLowerCase()); }
            else { version = kv[2].trim(); }
        } else if ( Object.hasOwn(BOTS, lc) ) {
            bot = lc;
        } else if ( Object.hasOwn(BROWSERS, lc) ) {
            browser = BROWSERS[lc];
        } else if ( Object.hasOwn(OSES, lc) ) {
            os = OSES[lc];
        } else if ( /^\d+(?:\.\d+)*$/.test(token) ) {
            version = token;
        }
    }

    let ua = custom;
    let chromium = 0;
    if ( custom !== '' ) {
        // Derive the profile from the given string.
        const s = custom;
        if ( /Android/.test(s) ) { os = 'android'; }
        else if ( /iPad/.test(s) ) { os = 'ipad'; }
        else if ( /iPhone|iPod/.test(s) ) { os = 'ios'; }
        else if ( /Windows/.test(s) ) { os = 'windows'; }
        else if ( /Macintosh|Mac OS X/.test(s) ) { os = 'mac'; }
        else if ( /CrOS/.test(s) ) { os = 'cros'; }
        else if ( /Linux|X11/.test(s) ) { os = 'linux'; }
        else { os = ''; }
        let m;
        browser = 'other';
        if ( (m = /(?:Firefox|FxiOS)\/(\d+)/.exec(s)) ) { browser = 'firefox'; version = m[1]; }
        else if ( (m = /(?:Edg|EdgA|EdgiOS|Edge)\/(\d+)/.exec(s)) ) { browser = 'edge'; version = m[1]; }
        else if ( (m = /OPR\/(\d+)/.exec(s)) ) { browser = 'opera'; version = m[1]; }
        else if ( (m = /SamsungBrowser\/(\d+)/.exec(s)) ) { browser = 'samsung'; version = m[1]; }
        else if ( (m = /(?:Chrome|CriOS)\/(\d+)/.exec(s)) ) { browser = 'chrome'; version = m[1]; }
        else if ( (m = /Version\/(\d+(?:\.\d+)?).*Safari\//.exec(s)) ) { browser = 'safari'; version = m[1]; }
        if ( (m = /Chrome\/(\d+)/.exec(s)) ) { chromium = parseInt(m[1], 10); }
    } else if ( bot !== '' ) {
        browser = 'bot';
        os = bot === 'googlebot' ? 'android' : 'linux';
        chromium = parseInt(version, 10) || VER.chrome;
        ua = BOTS[bot].replace('W.0.0.0', `${chromium}.0.0.0`);
    } else {
        if ( browser === '' && os === '' ) { return null; }
        if ( browser === '' ) {
            browser = os === 'ios' || os === 'ipad' || os === 'mac' ? 'safari' : 'chrome';
        }
        if ( os === '' ) {
            os = browser === 'safari' ? 'mac' : browser === 'samsung' ? 'android' : 'windows';
        }
        if ( browser === 'samsung' ) { os = 'android'; }
        if ( browser === 'safari' && /^(?:android|windows|linux)$/.test(os) ) { os = 'mac'; }
        const ios = os === 'ios' || os === 'ipad';
        const v = version || String(VER[browser]);
        const major = v.split('.')[0];
        chromium = browser === 'chrome' || browser === 'edge'
            ? parseInt(major, 10)
            : CHROMIUM_OF[browser] || 0;
        const sys = {
            windows: 'Windows NT 10.0; Win64; x64',
            mac: 'Macintosh; Intel Mac OS X 10_15_7',
            linux: 'X11; Linux x86_64',
            android: `Linux; Android 10; ${model || 'K'}`,
        };
        const apple = os === 'ipad'
            ? `iPad; CPU OS ${IOS_UA} like Mac OS X`
            : `iPhone; CPU iPhone OS ${IOS_UA} like Mac OS X`;
        const webkit = 'AppleWebKit/537.36 (KHTML, like Gecko)';
        const mobile = os === 'android' ? 'Mobile ' : '';
        switch ( browser ) {
        case 'firefox':
            if ( ios ) {
                ua = `Mozilla/5.0 (${apple}) AppleWebKit/605.1.15 (KHTML, like Gecko) FxiOS/${major}.0 Mobile/15E148 Safari/605.1.15`;
            } else if ( os === 'android' ) {
                ua = `Mozilla/5.0 (Android 16; Mobile; rv:${major}.0) Gecko/${major}.0 Firefox/${major}.0`;
            } else {
                const fx = os === 'windows' ? sys.windows
                    : os === 'mac' ? 'Macintosh; Intel Mac OS X 10.15'
                    : sys.linux;
                ua = `Mozilla/5.0 (${fx}; rv:${major}.0) Gecko/20100101 Firefox/${major}.0`;
            }
            break;
        case 'safari': {
            const sv = v.includes('.') ? v : `${v}.0`;
            ua = ios
                ? `Mozilla/5.0 (${apple}) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/${sv} Mobile/15E148 Safari/604.1`
                : `Mozilla/5.0 (${sys.mac}) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/${sv} Safari/605.1.15`;
            break;
        }
        case 'samsung':
            ua = `Mozilla/5.0 (Linux; Android 16; SM-S938B) ${webkit} SamsungBrowser/${major}.0 Chrome/${chromium}.0.0.0 Mobile Safari/537.36`;
            break;
        default: {
            // chrome, edge, opera
            if ( ios ) {
                const tag = browser === 'edge' ? 'EdgiOS' : 'CriOS';
                ua = `Mozilla/5.0 (${apple}) AppleWebKit/605.1.15 (KHTML, like Gecko) ${tag}/${major}.0.0.0 Mobile/15E148 Safari/604.1`;
                break;
            }
            const tail = browser === 'edge' ? ` ${os === 'android' ? 'EdgA' : 'Edg'}/${major}.0.0.0`
                : browser === 'opera' ? ` OPR/${major}.0.0.0`
                : '';
            ua = `Mozilla/5.0 (${sys[os]}) ${webkit} Chrome/${chromium}.0.0.0 ${mobile}Safari/537.36${tail}`;
            break;
        }}
        version = v;
    }

    // Derived navigator properties
    const isIos = os === 'ios' || os === 'ipad';
    const isFirefox = browser === 'firefox' && isIos === false;
    const isWebkit = browser === 'safari' || isIos;
    const hasUaData = isIos === false && chromium !== 0 &&
        /^(?:chrome|edge|opera|samsung)$/.test(browser);
    const platform = {
        windows: 'Win32', mac: 'MacIntel', linux: 'Linux x86_64',
        android: 'Linux armv81', ios: 'iPhone', ipad: 'iPad', cros: 'Linux x86_64',
    }[os] || '';
    const oscpu = isFirefox ? {
        windows: 'Windows NT 10.0; Win64; x64',
        mac: 'Intel Mac OS X 10.15',
        linux: 'Linux x86_64',
        android: 'Linux armv81',
    }[os] || null : null;
    const appVersion = isFirefox ? {
        windows: '5.0 (Windows)', mac: '5.0 (Macintosh)', linux: '5.0 (X11)',
        android: '5.0 (Android 16)',
    }[os] || '5.0' : ua.replace(/^Mozilla\//, '');
    const profile = {
        browser, os, version, ua,
        appVersion,
        platform,
        vendor: isFirefox ? '' : isWebkit ? 'Apple Computer, Inc.' : 'Google Inc.',
        product: 'Gecko',
        productSub: isFirefox ? '20100101' : '20030107',
        oscpu,
        buildID: isFirefox ? '20181001000000' : null,
        mobile: /Mobile|iPhone|iPod/.test(ua),
        protect,
        uaData: null,
        headers: null,
    };

    if ( hasUaData ) {
        // Same algorithm as Chromium for the GREASE brand.
        const seed = chromium;
        const chars = [ ' ', '(', ':', '-', '.', '/', ')', ';', '=', '?', '_' ];
        const grease = {
            brand: `Not${chars[seed % 11]}A${chars[(seed + 1) % 11]}Brand`,
            version: [ '8', '99', '24' ][seed % 3],
        };
        const name = {
            edge: 'Microsoft Edge', opera: 'Opera', samsung: 'Samsung Internet',
        }[browser] || 'Google Chrome';
        const own = parseInt(version, 10) || chromium;
        const order = [
            [ 0, 1, 2 ], [ 0, 2, 1 ], [ 1, 0, 2 ], [ 1, 2, 0 ], [ 2, 0, 1 ], [ 2, 1, 0 ],
        ][seed % 6];
        const major = [ grease, { brand: 'Chromium', version: String(chromium) }, { brand: name, version: String(own) } ];
        const full = [
            { brand: grease.brand, version: `${grease.version}.0.0.0` },
            { brand: 'Chromium', version: `${chromium}.0.0.0` },
            { brand: name, version: `${own}.0.0.0` },
        ];
        const brands = [], fullVersionList = [];
        for ( let i = 0; i < 3; i++ ) {
            brands[order[i]] = major[i];
            fullVersionList[order[i]] = full[i];
        }
        const uaPlatform = {
            windows: 'Windows', mac: 'macOS', linux: 'Linux', android: 'Android', cros: 'Chrome OS',
        }[os] || 'Unknown';
        profile.uaData = {
            brands, fullVersionList,
            mobile: profile.mobile,
            platform: uaPlatform,
            platformVersion: {
                windows: '10.0.0', mac: '15.5.0', linux: '6.8.0', android: '16.0.0', cros: '16000.0.0',
            }[os] || '',
            architecture: os === 'android' ? '' : 'x86',
            bitness: os === 'android' ? '' : '64',
            model: model || '',
            uaFullVersion: `${own}.0.0.0`,
            formFactors: [ profile.mobile ? 'Mobile' : 'Desktop' ],
        };
        const list = brands.map(b => `"${b.brand}";v="${b.version}"`).join(', ');
        profile.headers = {
            'sec-ch-ua': list,
            'sec-ch-ua-mobile': profile.mobile ? '?1' : '?0',
            'sec-ch-ua-platform': `"${uaPlatform}"`,
        };
    }
    return profile;
}
registerScriptlet(resolveUserAgent, {
    name: 'resolve-user-agent.fn',
});

/******************************************************************************/

// Captcha and login pages which must always see the real user agent, in pages
// and in request headers, so that they keep working. Shared with the
// background page, keep self-contained.
// Entries are `host` or `host/path-prefix`, and cover subdomains.

export function isProtectedUrl(url, extra = []) {
    const BUILTIN = [
        'google.com/recaptcha',
        'gstatic.com/recaptcha',
        'recaptcha.net',
        'accounts.google.com',
        'accounts.youtube.com',
        'gitlab.com/users/sign_in',
        'challenges.cloudflare.com',
        'hcaptcha.com',
        'arkoselabs.com',
        'captcha-delivery.com',
    ];
    let u;
    try { u = new URL(url); } catch { return false; }
    const host = u.hostname.toLowerCase();
    for ( const entry of BUILTIN.concat(extra) ) {
        const slash = entry.indexOf('/');
        const h = slash === -1 ? entry : entry.slice(0, slash);
        if ( host !== h && host.endsWith(`.${h}`) === false ) { continue; }
        if ( slash === -1 || u.pathname.startsWith(entry.slice(slash)) ) { return true; }
    }
    return false;
}
registerScriptlet(isProtectedUrl, {
    name: 'is-protected-url.fn',
});

/******************************************************************************/

export function userAgentSpoof(...args) {
    const safe = safeSelf();
    const logPrefix = safe.makeLogPrefix('ua', ...args);
    const profile = resolveUserAgent(args);
    if ( profile === null ) {
        safe.uboLog(logPrefix, 'No browser/os/user agent given, nothing to do');
        return;
    }
    if ( isProtectedUrl(self.location.href, profile.protect) ) {
        safe.uboLog(logPrefix, 'Protected page, keeping the real user agent');
        return;
    }
    const inWorker = typeof self.Navigator !== 'function';
    const proto = (inWorker ? self.WorkerNavigator : self.Navigator).prototype;
    const define = (name, value) => {
        const original = Object.getOwnPropertyDescriptor(proto, name);
        // Workers only have a subset of the properties
        if ( inWorker && original === undefined && name !== 'userAgentData' ) { return; }
        if ( value === null ) {
            if ( original ) { Reflect.deleteProperty(proto, name); }
            return;
        }
        const getter = Object.getOwnPropertyDescriptor({
            get [name]() { return value; }
        }, name).get;
        if ( original && original.get ) { proxyToStringFn(getter, original.get); }
        Object.defineProperty(proto, name, {
            get: getter,
            set: undefined,
            enumerable: true,
            configurable: true,
        });
    };
    define('userAgent', profile.ua);
    define('appVersion', profile.appVersion);
    define('platform', profile.platform);
    define('vendor', profile.vendor);
    define('product', profile.product);
    define('productSub', profile.productSub);
    define('oscpu', profile.oscpu);
    define('buildID', profile.buildID);
    const uad = profile.uaData;
    if ( uad === null ) {
        define('userAgentData', null);
    } else {
        const brands = Object.freeze(uad.brands.map(a => Object.freeze({ ...a })));
        const fullVersionList = uad.fullVersionList;
        const low = ( ) => ({ brands: brands.map(a => ({ ...a })), mobile: uad.mobile, platform: uad.platform });
        class NavigatorUAData {
            get brands() { return brands; }
            get mobile() { return uad.mobile; }
            get platform() { return uad.platform; }
            toJSON() { return low(); }
            getHighEntropyValues(hints) {
                if ( Array.isArray(hints) === false ) {
                    return Promise.reject(new TypeError(
                        "Failed to execute 'getHighEntropyValues' on 'NavigatorUAData': The provided value cannot be converted to a sequence."
                    ));
                }
                const out = low();
                for ( const hint of hints ) {
                    switch ( hint ) {
                    case 'architecture': out.architecture = uad.architecture; break;
                    case 'bitness': out.bitness = uad.bitness; break;
                    case 'model': out.model = uad.model; break;
                    case 'platformVersion': out.platformVersion = uad.platformVersion; break;
                    case 'uaFullVersion': out.uaFullVersion = uad.uaFullVersion; break;
                    case 'fullVersionList': out.fullVersionList = fullVersionList.map(a => ({ ...a })); break;
                    case 'wow64': out.wow64 = false; break;
                    case 'formFactors': out.formFactors = uad.formFactors.slice(); break;
                    default: break;
                    }
                }
                return Promise.resolve(out);
            }
        }
        Object.defineProperty(NavigatorUAData.prototype, Symbol.toStringTag, {
            value: 'NavigatorUAData', configurable: true,
        });
        Object.defineProperty(self, 'NavigatorUAData', {
            value: NavigatorUAData, writable: true, configurable: true, enumerable: false,
        });
        define('userAgentData', new NavigatorUAData());
    }
    safe.uboLog(logPrefix, `Spoofed as ${profile.ua}`);
    // Workers: blob: workers here, others in define-net.js
    if ( inWorker === false ) {
        spoofWorkers(buildWorkerPayload(
            [ proxyToStringFn, resolveUserAgent, isProtectedUrl, userAgentSpoof, spoofWorkers, buildWorkerPayload ],
            [ `userAgentSpoof(...${JSON.stringify(args)})` ]
        ));
    }
}
registerScriptlet(userAgentSpoof, {
    name: 'ua.js',
    aliases: [
        'user-agent.js',
        'useragent.js',
    ],
    dependencies: [
        buildWorkerPayload,
        isProtectedUrl,
        proxyToStringFn,
        resolveUserAgent,
        safeSelf,
        spoofWorkers,
    ],
});
""")

apply(
    'ua: register scriptlet',
    'src/js/resources/scriptlets.js',
    "'./define-ua.js'",
    [(
        "import './create-html.js';\n",
        "import './create-html.js';\nimport './define-ua.js';\n",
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

print("\nAll patch5 changes applied.")
