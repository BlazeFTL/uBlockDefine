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
# Scriptlet `geo`
#
# Adds the `geo` scriptlet (replaces the "GeoSpoof" extension):
#     example.com##+js(geo, india)
#     example.com##+js(geo, india, mumbai)
#     example.com##+js(geo, 28.6139, 77.2090)
# Spoofs navigator.geolocation, the geolocation permission state and the time zone,
# also in Web Workers (blob: workers here, other workers in patch6_net.py).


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
create('geo: scriptlet', 'src/js/resources/define-geo.js', r"""/*******************************************************************************

    uBlockOrigin Define - `geo` scriptlet

    Spoof the location of a site: navigator.geolocation, the permission
    state, and the time zone (Date, Intl, Temporal), also inside Web Workers.

    Syntax: example.com##+js(geo, <place>[, <place>][, option...])

    Place, one of:
        india                   A country. If the country has several known
                                locations, one is picked automatically, and
                                stays the same for a given site.
        india, mumbai           A city of that country.
        mumbai                  A known city.
        28.6139, 77.2090        Latitude, longitude.
        (nothing)               With tz=..., only the time zone is spoofed.

    Options:
        tz=Asia/Kolkata         Override the time zone.
        acc=30                  Accuracy in meters (default: about 20).
        random                  Pick a new random location at every page load
                                instead of a stable one.
        notz                    Do not spoof the time zone.

    Examples:
        example.com##+js(geo, india)
        example.com##+js(geo, india, mumbai)
        example.com##+js(geo, 51.5074, -0.1278)
        example.com##+js(geo, japan, random)
        example.com##+js(geo, tz=Asia/Dhaka)

*/

import { buildWorkerPayload, spoofWorkers } from './define-workers.js';
import { proxyToStringFn } from './proxy-apply.js';
import { registerScriptlet } from './base.js';
import { safeSelf } from './safe-self.js';

/******************************************************************************/

// Resolve scriptlet arguments into a place. Self-contained.
//
// Table format, one country per entry:
//   'name,alias...|default time zone|city,lat,lon[,time zone]|...'

export function resolveGeoPlace(args = [], seedText = '') {
    const TABLE = [
        'india,in|Asia/Kolkata|New Delhi,28.6139,77.2090|Mumbai,19.0760,72.8777|Bengaluru,12.9716,77.5946|Chennai,13.0827,80.2707|Kolkata,22.5726,88.3639|Hyderabad,17.3850,78.4867|Pune,18.5204,73.8567|Ahmedabad,23.0225,72.5714',
        'united-states,us,usa,america,united-states-of-america|America/New_York|New York,40.7128,-74.0060|Los Angeles,34.0522,-118.2437,America/Los_Angeles|Chicago,41.8781,-87.6298,America/Chicago|Houston,29.7604,-95.3698,America/Chicago|Phoenix,33.4484,-112.0740,America/Phoenix|Seattle,47.6062,-122.3321,America/Los_Angeles|Miami,25.7617,-80.1918|Denver,39.7392,-104.9903,America/Denver|San Francisco,37.7749,-122.4194,America/Los_Angeles|Atlanta,33.7490,-84.3880',
        'united-kingdom,uk,gb,britain,england,great-britain|Europe/London|London,51.5074,-0.1278|Manchester,53.4808,-2.2426|Birmingham,52.4862,-1.8904|Edinburgh,55.9533,-3.1883|Glasgow,55.8642,-4.2518',
        'canada,ca|America/Toronto|Toronto,43.6532,-79.3832|Vancouver,49.2827,-123.1207,America/Vancouver|Montreal,45.5017,-73.5673|Calgary,51.0447,-114.0719,America/Edmonton|Ottawa,45.4215,-75.6972',
        'australia,au|Australia/Sydney|Sydney,-33.8688,151.2093|Melbourne,-37.8136,144.9631,Australia/Melbourne|Brisbane,-27.4698,153.0251,Australia/Brisbane|Perth,-31.9505,115.8605,Australia/Perth|Adelaide,-34.9285,138.6007,Australia/Adelaide',
        'germany,de|Europe/Berlin|Berlin,52.5200,13.4050|Munich,48.1351,11.5820|Frankfurt,50.1109,8.6821|Hamburg,53.5511,9.9937|Cologne,50.9375,6.9603',
        'france,fr|Europe/Paris|Paris,48.8566,2.3522|Lyon,45.7640,4.8357|Marseille,43.2965,5.3698|Toulouse,43.6047,1.4442',
        'netherlands,nl,holland|Europe/Amsterdam|Amsterdam,52.3676,4.9041|Rotterdam,51.9244,4.4777|The Hague,52.0705,4.3007|Utrecht,52.0907,5.1214',
        'spain,es|Europe/Madrid|Madrid,40.4168,-3.7038|Barcelona,41.3874,2.1686|Valencia,39.4699,-0.3763|Seville,37.3891,-5.9845',
        'italy,it|Europe/Rome|Rome,41.9028,12.4964|Milan,45.4642,9.1900|Naples,40.8518,14.2681|Turin,45.0703,7.6869',
        'sweden,se|Europe/Stockholm|Stockholm,59.3293,18.0686|Gothenburg,57.7089,11.9746|Malmo,55.6050,13.0038',
        'norway,no|Europe/Oslo|Oslo,59.9139,10.7522|Bergen,60.3913,5.3221',
        'switzerland,ch|Europe/Zurich|Zurich,47.3769,8.5417|Geneva,46.2044,6.1432|Bern,46.9480,7.4474',
        'poland,pl|Europe/Warsaw|Warsaw,52.2297,21.0122|Krakow,50.0647,19.9450|Gdansk,54.3520,18.6466',
        'ireland,ie|Europe/Dublin|Dublin,53.3498,-6.2603|Cork,51.8985,-8.4756',
        'portugal,pt|Europe/Lisbon|Lisbon,38.7223,-9.1393|Porto,41.1579,-8.6291',
        'austria,at|Europe/Vienna|Vienna,48.2082,16.3738|Salzburg,47.8095,13.0550',
        'belgium,be|Europe/Brussels|Brussels,50.8503,4.3517|Antwerp,51.2194,4.4025',
        'denmark,dk|Europe/Copenhagen|Copenhagen,55.6761,12.5683|Aarhus,56.1629,10.2039',
        'finland,fi|Europe/Helsinki|Helsinki,60.1699,24.9384|Tampere,61.4978,23.7610',
        'czechia,cz,czech-republic|Europe/Prague|Prague,50.0755,14.4378|Brno,49.1951,16.6068',
        'romania,ro|Europe/Bucharest|Bucharest,44.4268,26.1025|Cluj-Napoca,46.7712,23.6236',
        'greece,gr|Europe/Athens|Athens,37.9838,23.7275|Thessaloniki,40.6401,22.9444',
        'hungary,hu|Europe/Budapest|Budapest,47.4979,19.0402|Debrecen,47.5316,21.6273',
        'ukraine,ua|Europe/Kyiv|Kyiv,50.4501,30.5234|Lviv,49.8397,24.0297',
        'russia,ru|Europe/Moscow|Moscow,55.7558,37.6173|Saint Petersburg,59.9311,30.3609|Novosibirsk,55.0084,82.9357,Asia/Novosibirsk|Yekaterinburg,56.8389,60.6057,Asia/Yekaterinburg',
        'turkey,tr,turkiye|Europe/Istanbul|Istanbul,41.0082,28.9784|Ankara,39.9334,32.8597|Izmir,38.4237,27.1428',
        'israel,il|Asia/Jerusalem|Tel Aviv,32.0853,34.7818|Jerusalem,31.7683,35.2137|Haifa,32.7940,34.9896',
        'uae,ae,united-arab-emirates|Asia/Dubai|Dubai,25.2048,55.2708|Abu Dhabi,24.4539,54.3773|Sharjah,25.3463,55.4209',
        'saudi-arabia,sa,ksa|Asia/Riyadh|Riyadh,24.7136,46.6753|Jeddah,21.4858,39.1925|Mecca,21.3891,39.8579|Dammam,26.4207,50.0888',
        'qatar,qa|Asia/Qatar|Doha,25.2854,51.5310',
        'egypt,eg|Africa/Cairo|Cairo,30.0444,31.2357|Alexandria,31.2001,29.9187|Giza,30.0131,31.2089',
        'morocco,ma|Africa/Casablanca|Casablanca,33.5731,-7.5898|Rabat,34.0209,-6.8416|Marrakesh,31.6295,-7.9811',
        'south-africa,za|Africa/Johannesburg|Johannesburg,-26.2041,28.0473|Cape Town,-33.9249,18.4241|Durban,-29.8587,31.0218|Pretoria,-25.7479,28.2293',
        'nigeria,ng|Africa/Lagos|Lagos,6.5244,3.3792|Abuja,9.0765,7.3986|Kano,12.0022,8.5920',
        'kenya,ke|Africa/Nairobi|Nairobi,-1.2921,36.8219|Mombasa,-4.0435,39.6682',
        'japan,jp|Asia/Tokyo|Tokyo,35.6762,139.6503|Osaka,34.6937,135.5023|Kyoto,35.0116,135.7681|Yokohama,35.4437,139.6380|Sapporo,43.0618,141.3545',
        'south-korea,kr,korea|Asia/Seoul|Seoul,37.5665,126.9780|Busan,35.1796,129.0756|Incheon,37.4563,126.7052',
        'china,cn|Asia/Shanghai|Beijing,39.9042,116.4074|Shanghai,31.2304,121.4737|Shenzhen,22.5431,114.0579|Guangzhou,23.1291,113.2644|Chengdu,30.5728,104.0668',
        'hong-kong,hk|Asia/Hong_Kong|Hong Kong,22.3193,114.1694',
        'taiwan,tw|Asia/Taipei|Taipei,25.0330,121.5654|Kaohsiung,22.6273,120.3014',
        'singapore,sg|Asia/Singapore|Singapore,1.3521,103.8198',
        'malaysia,my|Asia/Kuala_Lumpur|Kuala Lumpur,3.1390,101.6869|George Town,5.4141,100.3288|Johor Bahru,1.4927,103.7414',
        'indonesia,id|Asia/Jakarta|Jakarta,-6.2088,106.8456|Surabaya,-7.2575,112.7521|Denpasar,-8.6705,115.2126,Asia/Makassar|Medan,3.5952,98.6722',
        'thailand,th|Asia/Bangkok|Bangkok,13.7563,100.5018|Chiang Mai,18.7883,98.9853|Phuket,7.8804,98.3923',
        'vietnam,vn|Asia/Ho_Chi_Minh|Ho Chi Minh City,10.8231,106.6297|Hanoi,21.0285,105.8542|Da Nang,16.0544,108.2022',
        'philippines,ph|Asia/Manila|Manila,14.5995,120.9842|Cebu City,10.3157,123.8854|Davao,7.1907,125.4553',
        'pakistan,pk|Asia/Karachi|Karachi,24.8607,67.0011|Lahore,31.5204,74.3587|Islamabad,33.6844,73.0479|Rawalpindi,33.5651,73.0169',
        'bangladesh,bd|Asia/Dhaka|Dhaka,23.8103,90.4125|Chittagong,22.3569,91.7832|Khulna,22.8456,89.5403|Sylhet,24.8949,91.8687',
        'sri-lanka,lk|Asia/Colombo|Colombo,6.9271,79.8612|Kandy,7.2906,80.6337',
        'nepal,np|Asia/Kathmandu|Kathmandu,27.7172,85.3240|Pokhara,28.2096,83.9856',
        'new-zealand,nz|Pacific/Auckland|Auckland,-36.8509,174.7645|Wellington,-41.2866,174.7756|Christchurch,-43.5321,172.6362',
        'brazil,br|America/Sao_Paulo|Sao Paulo,-23.5505,-46.6333|Rio de Janeiro,-22.9068,-43.1729|Brasilia,-15.7939,-47.8828|Salvador,-12.9777,-38.5016,America/Bahia|Manaus,-3.1190,-60.0217,America/Manaus',
        'argentina,ar|America/Argentina/Buenos_Aires|Buenos Aires,-34.6037,-58.3816|Cordoba,-31.4201,-64.1888|Rosario,-32.9442,-60.6505',
        'chile,cl|America/Santiago|Santiago,-33.4489,-70.6693|Valparaiso,-33.0472,-71.6127',
        'colombia,co|America/Bogota|Bogota,4.7110,-74.0721|Medellin,6.2442,-75.5812|Cali,3.4516,-76.5320',
        'peru,pe|America/Lima|Lima,-12.0464,-77.0428|Cusco,-13.5320,-71.9675',
        'mexico,mx|America/Mexico_City|Mexico City,19.4326,-99.1332|Guadalajara,20.6597,-103.3496|Monterrey,25.6866,-100.3161,America/Monterrey|Cancun,21.1619,-86.8515,America/Cancun|Tijuana,32.5149,-117.0382,America/Tijuana',
    ];
    const norm = s => s.trim().toLowerCase().replace(/[\s_.]+/g, '-');
    const countries = [];
    for ( const entry of TABLE ) {
        const [ names, tz, ...cities ] = entry.split('|');
        const keys = names.split(',');
        countries.push({
            key: keys[0],
            keys,
            tz,
            cities: cities.map(a => {
                const [ name, lat, lon, ctz ] = a.split(',');
                return { name, key: norm(name), lat: +lat, lon: +lon, tz: ctz || tz };
            }),
        });
    }
    const fnv = text => {
        let h = 0x811c9dc5;
        for ( let i = 0; i < text.length; i++ ) {
            h ^= text.charCodeAt(i);
            h = Math.imul(h, 0x01000193) >>> 0;
        }
        return h;
    };

    // Parse arguments
    const nums = [], words = [];
    let tzOption = '', accuracy = 0, noTz = false, random = false;
    for ( const arg of args ) {
        if ( typeof arg !== 'string' ) { continue; }
        const token = arg.trim();
        if ( token === '' ) { continue; }
        const lc = token.toLowerCase();
        let m;
        if ( /^[+-]?\d+(?:\.\d+)?$/.test(token) ) {
            nums.push(parseFloat(token));
        } else if ( lc === 'random' ) {
            random = true;
        } else if ( lc === 'notz' ) {
            noTz = true;
        } else if ( (m = /^(?:tz|timezone)=(.+)$/i.exec(token)) ) {
            tzOption = m[1].trim();
        } else if ( (m = /^(?:acc|accuracy)=(\d+(?:\.\d+)?)$/i.exec(token)) ) {
            accuracy = parseFloat(m[1]);
        } else {
            words.push(norm(token));
        }
    }

    // Resolve place
    let lat = NaN, lon = NaN, tz = '', label = '', fromTable = false;
    const pick = (list, salt) => list[random
        ? Math.floor(Math.random() * list.length)
        : fnv(`${seedText}|${salt}`) % list.length
    ];
    if ( nums.length >= 2 ) {
        [ lat, lon ] = nums;
        if ( lat < -90 || lat > 90 || lon < -180 || lon > 180 ) { return null; }
        label = `${lat}, ${lon}`;
        // Nearest known city gives the time zone, unless it is too far
        let best = 1500;
        for ( const country of countries ) {
            for ( const city of country.cities ) {
                const rad = Math.PI / 180;
                const a = Math.sin((city.lat - lat) * rad / 2) ** 2 +
                    Math.cos(lat * rad) * Math.cos(city.lat * rad) *
                    Math.sin((city.lon - lon) * rad / 2) ** 2;
                const d = 12742 * Math.asin(Math.sqrt(a));
                if ( d < best ) { best = d; tz = city.tz; }
            }
        }
        if ( tz === '' ) {
            const hours = Math.round(lon / 15);
            tz = hours === 0 ? 'Etc/GMT' : hours > 0 ? `Etc/GMT-${hours}` : `Etc/GMT+${-hours}`;
        }
    } else if ( words.length !== 0 ) {
        const country = countries.find(a => a.keys.includes(words[0]));
        let city;
        if ( country !== undefined ) {
            if ( words.length > 1 ) {
                city = country.cities.find(a => a.key === words[1]) ||
                    country.cities.find(a => a.key.includes(words[1]));
            }
            city = city || pick(country.cities, country.key);
        } else {
            for ( const c of countries ) {
                city = c.cities.find(a => a.key === words[0]);
                if ( city !== undefined ) { break; }
            }
            if ( city === undefined ) {
                for ( const c of countries ) {
                    city = c.cities.find(a => a.key.includes(words[0]));
                    if ( city !== undefined ) { break; }
                }
            }
        }
        if ( city === undefined ) { return null; }
        // Small stable offset so that coordinates are not the exact city center
        const j1 = random ? Math.random() : (fnv(`${seedText}|lat`) % 2001) / 2000;
        const j2 = random ? Math.random() : (fnv(`${seedText}|lon`) % 2001) / 2000;
        lat = Math.round((city.lat + (j1 - 0.5) * 0.02) * 1e6) / 1e6;
        lon = Math.round((city.lon + (j2 - 0.5) * 0.02) * 1e6) / 1e6;
        tz = city.tz;
        label = city.name;
        fromTable = true;
    }
    const hasCoords = Number.isFinite(lat) && Number.isFinite(lon);
    if ( tzOption !== '' ) { tz = tzOption; }
    if ( noTz ) { tz = ''; }
    if ( hasCoords === false && tz === '' ) { return null; }
    if ( accuracy === 0 ) {
        accuracy = 18 + (random ? Math.floor(Math.random() * 7) : fnv(`${seedText}|acc`) % 7);
    }
    return { hasCoords, lat, lon, accuracy, tz, label, fromTable };
}
registerScriptlet(resolveGeoPlace, {
    name: 'resolve-geo-place.fn',
});

/******************************************************************************/

export function spoofGeolocation(lat, lon, accuracy) {
    const Geolocation = self.Geolocation;
    if ( typeof Geolocation !== 'function' ) { return; }
    const proto = Geolocation.prototype;
    const makePosition = ( ) => {
        const values = {
            latitude: lat, longitude: lon, accuracy,
            altitude: null, altitudeAccuracy: null, heading: null, speed: null,
        };
        const coords = Object.create(self.GeolocationCoordinates?.prototype ?? Object.prototype);
        for ( const [ k, v ] of Object.entries(values) ) {
            Object.defineProperty(coords, k, { value: v, configurable: true });
        }
        Object.defineProperty(coords, 'toJSON', {
            value: function toJSON() { return { ...values }; }, configurable: true,
        });
        const position = Object.create(self.GeolocationPosition?.prototype ?? Object.prototype);
        Object.defineProperty(position, 'coords', { value: coords, configurable: true });
        Object.defineProperty(position, 'timestamp', { value: Date.now(), configurable: true });
        Object.defineProperty(position, 'toJSON', {
            value: function toJSON() {
                return { coords: coords.toJSON(), timestamp: position.timestamp };
            },
            configurable: true,
        });
        return position;
    };
    const delay = ( ) => 20 + Math.floor(Math.random() * 90);
    const watchers = new Map();
    let watchId = 0;
    const replacements = {
        getCurrentPosition(success, ...rest) {
            if ( typeof success !== 'function' ) {
                throw new TypeError("Geolocation.getCurrentPosition: Argument 1 is not a function.");
            }
            self.setTimeout(( ) => { success(makePosition()); }, delay());
        },
        watchPosition(success, ...rest) {
            if ( typeof success !== 'function' ) {
                throw new TypeError("Geolocation.watchPosition: Argument 1 is not a function.");
            }
            const id = ++watchId;
            watchers.set(id, self.setTimeout(( ) => {
                watchers.delete(id);
                success(makePosition());
            }, delay()));
            return id;
        },
        clearWatch(id) {
            const timer = watchers.get(id);
            if ( timer === undefined ) { return; }
            self.clearTimeout(timer);
            watchers.delete(id);
        },
    };
    for ( const name of Object.keys(replacements) ) {
        const original = proto[name];
        const replacement = replacements[name];
        if ( typeof original === 'function' ) {
            Object.defineProperty(replacement, 'length', { value: 1, configurable: true });
            proxyToStringFn(replacement, original);
        }
        Object.defineProperty(proto, name, {
            value: replacement, writable: true, configurable: true, enumerable: true,
        });
    }
    // Permissions: report geolocation as granted
    const Permissions = self.Permissions;
    if ( typeof Permissions === 'function' && typeof Permissions.prototype.query === 'function' ) {
        const originalQuery = Permissions.prototype.query;
        const query = {
            query(descriptor) {
                const promise = Reflect.apply(originalQuery, this, [ descriptor ]);
                if ( descriptor?.name !== 'geolocation' ) { return promise; }
                return promise.then(status => new Proxy(status, {
                    get(target, prop) {
                        if ( prop === 'state' ) { return 'granted'; }
                        const value = Reflect.get(target, prop, target);
                        return typeof value === 'function' ? value.bind(target) : value;
                    },
                    set(target, prop, value) {
                        return Reflect.set(target, prop, value, target);
                    },
                }));
            },
        }.query;
        proxyToStringFn(query, originalQuery);
        Object.defineProperty(Permissions.prototype, 'query', {
            value: query, writable: true, configurable: true, enumerable: true,
        });
    }
}
registerScriptlet(spoofGeolocation, {
    name: 'spoof-geolocation.fn',
    dependencies: [
        proxyToStringFn,
    ],
});

/******************************************************************************/

// Time zone spoofing. Returns the effective time zone identifier, or an empty
// string if the time zone is not valid.

export function spoofTimezone(timeZone) {
    const OrigDate = self.Date;
    const NativeDTF = self.Intl.DateTimeFormat;
    let tz;
    try {
        tz = new NativeDTF('en-US', { timeZone }).resolvedOptions().timeZone;
    } catch {
        return '';
    }
    const dp = OrigDate.prototype;
    const nat = {};
    for ( const name of Object.getOwnPropertyNames(dp) ) {
        if ( typeof dp[name] === 'function' ) { nat[name] = dp[name]; }
    }
    const call = (name, date, ...args) => Reflect.apply(nat[name], date, args);
    const DAYS = [ 'Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat' ];
    const MONTHS = [ 'Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec' ];
    const pad = (n, w = 2) => String(n).padStart(w, '0');
    const dtf = new NativeDTF('en-US', {
        timeZone: tz, hourCycle: 'h23',
        year: 'numeric', month: 'numeric', day: 'numeric',
        hour: 'numeric', minute: 'numeric', second: 'numeric',
    });
    const dtfName = new NativeDTF('en-US', { timeZone: tz, timeZoneName: 'long' });

    // Offset, in ms, to add to an epoch to obtain the wall clock time in `tz`
    const offsetCache = new Map();
    const offsetAt = t => {
        if ( Number.isFinite(t) === false ) { return 0; }
        let offset = offsetCache.get(t);
        if ( offset !== undefined ) { return offset; }
        try {
            const f = { year: 1970, month: 1, day: 1, hour: 0, minute: 0, second: 0 };
            for ( const part of dtf.formatToParts(t) ) {
                if ( Object.hasOwn(f, part.type) ) { f[part.type] = parseInt(part.value, 10); }
            }
            const tmp = new OrigDate(0);
            call('setUTCFullYear', tmp, f.year, f.month - 1, f.day);
            call('setUTCHours', tmp, f.hour % 24, f.minute, f.second, 0);
            offset = call('getTime', tmp) - Math.floor(t / 1000) * 1000;
        } catch {
            offset = 0;
        }
        if ( offsetCache.size > 1000 ) { offsetCache.clear(); }
        offsetCache.set(t, offset);
        return offset;
    };
    const tmpDate = new OrigDate(0);
    const fieldsAt = t => {
        call('setTime', tmpDate, t + offsetAt(t));
        return [
            call('getUTCFullYear', tmpDate), call('getUTCMonth', tmpDate),
            call('getUTCDate', tmpDate), call('getUTCHours', tmpDate),
            call('getUTCMinutes', tmpDate), call('getUTCSeconds', tmpDate),
            call('getUTCMilliseconds', tmpDate), call('getUTCDay', tmpDate),
        ];
    };
    // Epoch of a wall clock time in `tz`
    const epochFrom = (y, mo, d, h, mi, s, ms) => {
        const tmp = new OrigDate(0);
        call('setUTCFullYear', tmp, y, mo, d);
        call('setUTCHours', tmp, h, mi, s, ms);
        const naive = call('getTime', tmp);
        if ( Number.isFinite(naive) === false ) { return NaN; }
        const o1 = offsetAt(naive);
        let t = naive - o1;
        const o2 = offsetAt(t);
        if ( o2 !== o1 ) { t = naive - o2; }
        return t;
    };
    const zoneText = t => {
        const minutes = Math.round(offsetAt(t) / 60000);
        const sign = minutes < 0 ? '-' : '+';
        const abs = Math.abs(minutes);
        let name = '';
        try {
            name = dtfName.formatToParts(t).find(a => a.type === 'timeZoneName')?.value || '';
        } catch {
        }
        return `GMT${sign}${pad(Math.floor(abs / 60))}${pad(abs % 60)}${name && ` (${name})`}`;
    };
    const dateText = f => `${DAYS[f[7]]} ${MONTHS[f[1]]} ${pad(f[2])} ${f[0] < 0 ? `-${pad(-f[0], 6)}` : pad(f[0], 4)}`;
    const timeText = f => `${pad(f[3])}:${pad(f[4])}:${pad(f[5])}`;
    const withTz = options => {
        if ( options === undefined ) { return { timeZone: tz }; }
        if ( options !== null && typeof options === 'object' && options.timeZone === undefined ) {
            return Object.assign({}, options, { timeZone: tz });
        }
        return options;
    };

    // Methods. Defined with the method syntax so that they have no
    // `prototype` property, like native methods.
    const methods = {
        getTimezoneOffset() {
            const t = call('getTime', this);
            return t !== t ? NaN : -offsetAt(t) / 60000;
        },
        toString() {
            const t = call('getTime', this);
            if ( t !== t ) { return 'Invalid Date'; }
            const f = fieldsAt(t);
            return `${dateText(f)} ${timeText(f)} ${zoneText(t)}`;
        },
        toDateString() {
            const t = call('getTime', this);
            return t !== t ? 'Invalid Date' : dateText(fieldsAt(t));
        },
        toTimeString() {
            const t = call('getTime', this);
            return t !== t ? 'Invalid Date' : `${timeText(fieldsAt(t))} ${zoneText(t)}`;
        },
        toLocaleString(locales, options) {
            return Reflect.apply(nat.toLocaleString, this, [ locales, withTz(options) ]);
        },
        toLocaleDateString(locales, options) {
            return Reflect.apply(nat.toLocaleDateString, this, [ locales, withTz(options) ]);
        },
        toLocaleTimeString(locales, options) {
            return Reflect.apply(nat.toLocaleTimeString, this, [ locales, withTz(options) ]);
        },
        getYear() {
            const t = call('getTime', this);
            return t !== t ? NaN : fieldsAt(t)[0] - 1900;
        },
    };
    const getters = {
        getFullYear: 0, getMonth: 1, getDate: 2, getHours: 3, getMinutes: 4,
        getSeconds: 5, getMilliseconds: 6, getDay: 7,
    };
    for ( const [ name, index ] of Object.entries(getters) ) {
        methods[name] = { [name]() {
            const t = call('getTime', this);
            return t !== t ? NaN : fieldsAt(t)[index];
        } }[name];
    }
    const setters = {
        setFullYear: [ 0, 3 ], setMonth: [ 1, 2 ], setDate: [ 2, 1 ], setHours: [ 3, 4 ],
        setMinutes: [ 4, 3 ], setSeconds: [ 5, 2 ], setMilliseconds: [ 6, 1 ],
    };
    for ( const [ name, [ first, max ] ] of Object.entries(setters) ) {
        methods[name] = { [name](...args) {
            let t = call('getTime', this);
            let f;
            if ( t !== t ) {
                if ( name !== 'setFullYear' ) { return NaN; }
                f = [ 1970, 0, 1, 0, 0, 0, 0 ];
            } else {
                f = fieldsAt(t);
            }
            if ( args.length === 0 ) { f[first] = NaN; }
            for ( let i = 0; i < max && i < args.length; i++ ) { f[first + i] = Number(args[i]); }
            t = epochFrom(f[0], f[1], f[2], f[3], f[4], f[5], f[6]);
            return call('setTime', this, t);
        } }[name];
    }
    const lengths = {
        setFullYear: 3, setMonth: 2, setDate: 1, setHours: 4, setMinutes: 3,
        setSeconds: 2, setMilliseconds: 1, toLocaleString: 0, toLocaleDateString: 0,
        toLocaleTimeString: 0,
    };
    for ( const [ name, method ] of Object.entries(methods) ) {
        const original = nat[name];
        if ( typeof original !== 'function' ) { continue; }
        Object.defineProperty(method, 'length', {
            value: Object.hasOwn(lengths, name) ? lengths[name] : 0, configurable: true,
        });
        proxyToStringFn(method, original);
        Object.defineProperty(dp, name, {
            value: method, writable: true, configurable: true, enumerable: false,
        });
    }

    // Date constructor, Date.parse()
    const isUTCDateOnly = s => /^[+-]?\d{4,6}(?:-\d{2}(?:-\d{2})?)?$/.test(s);
    const hasZone = s => /(?:Z|[+-]\d{2}:?\d{2}|\b(?:GMT|UTC|UT|[ECMP][SD]T))(?:\s*\(.*\))?\s*$/i.test(s);
    const parse = s => {
        const t = OrigDate.parse(s);
        if ( Number.isFinite(t) === false ) { return t; }
        const str = String(s).trim();
        if ( isUTCDateOnly(str) || hasZone(str) ) { return t; }
        // The browser interpreted the string in the real time zone
        const real = new OrigDate(t);
        return epochFrom(
            call('getFullYear', real), call('getMonth', real), call('getDate', real),
            call('getHours', real), call('getMinutes', real), call('getSeconds', real),
            call('getMilliseconds', real)
        );
    };
    const SpoofedDate = function(...args) {
        if ( new.target === undefined ) {
            return Reflect.apply(methods.toString, new OrigDate(), []);
        }
        let t;
        if ( args.length === 0 ) {
            t = OrigDate.now();
        } else if ( args.length === 1 ) {
            let v = args[0];
            if ( v instanceof OrigDate ) {
                t = call('getTime', v);
            } else {
                if ( v !== null && typeof v === 'object' ) {
                    const toPrimitive = v[Symbol.toPrimitive];
                    if ( typeof toPrimitive === 'function' ) {
                        v = Reflect.apply(toPrimitive, v, [ 'default' ]);
                    } else {
                        const valueOf = v.valueOf();
                        v = valueOf === null || typeof valueOf !== 'object' ? valueOf : String(v);
                    }
                }
                t = typeof v === 'string' ? parse(v) : v;
            }
        } else {
            const n = args.map(a => Number(a));
            if ( n[0] >= 0 && n[0] <= 99 ) { n[0] = 1900 + Math.trunc(n[0]); }
            t = epochFrom(
                n[0], n[1],
                args.length > 2 ? n[2] : 1,
                args.length > 3 ? n[3] : 0,
                args.length > 4 ? n[4] : 0,
                args.length > 5 ? n[5] : 0,
                args.length > 6 ? n[6] : 0
            );
        }
        return Reflect.construct(OrigDate, [ t ], new.target);
    };
    Object.defineProperty(SpoofedDate, 'name', { value: 'Date', configurable: true });
    Object.defineProperty(SpoofedDate, 'length', { value: 7, configurable: true });
    Object.defineProperty(SpoofedDate, 'prototype', { value: dp, writable: false });
    for ( const name of Object.getOwnPropertyNames(OrigDate) ) {
        if ( /^(?:length|name|prototype|parse)$/.test(name) ) { continue; }
        Object.defineProperty(SpoofedDate, name, Object.getOwnPropertyDescriptor(OrigDate, name));
    }
    const spoofedParse = { parse(s) { return parse(s); } }.parse;
    Object.defineProperty(spoofedParse, 'length', { value: 1, configurable: true });
    proxyToStringFn(spoofedParse, OrigDate.parse);
    Object.defineProperty(SpoofedDate, 'parse', {
        value: spoofedParse, writable: true, configurable: true,
    });
    proxyToStringFn(SpoofedDate, OrigDate);
    Object.defineProperty(dp, 'constructor', {
        value: SpoofedDate, writable: true, configurable: true,
    });
    Object.defineProperty(self, 'Date', {
        value: SpoofedDate, writable: true, configurable: true,
    });

    // Intl.DateTimeFormat
    const SpoofedDTF = function DateTimeFormat(locales, options) {
        const args = [ locales, withTz(options) ];
        return new.target === undefined
            ? Reflect.apply(NativeDTF, this, args)
            : Reflect.construct(NativeDTF, args, new.target);
    };
    Object.defineProperty(SpoofedDTF, 'length', { value: 0, configurable: true });
    Object.defineProperty(SpoofedDTF, 'prototype', { value: NativeDTF.prototype, writable: false });
    Object.defineProperty(SpoofedDTF, 'supportedLocalesOf', {
        value: NativeDTF.supportedLocalesOf, writable: true, configurable: true,
    });
    proxyToStringFn(SpoofedDTF, NativeDTF);
    Object.defineProperty(NativeDTF.prototype, 'constructor', {
        value: SpoofedDTF, writable: true, configurable: true,
    });
    Object.defineProperty(self.Intl, 'DateTimeFormat', {
        value: SpoofedDTF, writable: true, configurable: true,
    });

    // Temporal, where available
    const Now = self.Temporal?.Now;
    if ( Now ) {
        const wrap = (name, fn) => {
            const original = Now[name];
            if ( typeof original !== 'function' ) { return; }
            const wrapped = { [name](...args) { return fn(original, args); } }[name];
            proxyToStringFn(wrapped, original);
            Object.defineProperty(Now, name, {
                value: wrapped, writable: true, configurable: true, enumerable: true,
            });
        };
        wrap('timeZoneId', ( ) => tz);
        wrap('timeZone', ( ) => tz);
        for ( const name of [ 'zonedDateTimeISO', 'plainDateTimeISO', 'plainDateISO', 'plainTimeISO' ] ) {
            wrap(name, (original, args) => Reflect.apply(original, Now, [ args[0] ?? tz ]));
        }
    }
    return tz;
}
registerScriptlet(spoofTimezone, {
    name: 'spoof-timezone.fn',
    dependencies: [
        proxyToStringFn,
    ],
});

/******************************************************************************/

export function geoSpoof(...args) {
    const safe = safeSelf();
    const logPrefix = safe.makeLogPrefix('geo', ...args);
    const place = resolveGeoPlace(args, self.location.hostname);
    if ( place === null ) {
        safe.uboLog(logPrefix, 'Unknown place, nothing to do');
        return;
    }
    if ( place.tz !== '' ) {
        const tz = spoofTimezone(place.tz);
        if ( tz === '' ) {
            safe.uboLog(logPrefix, `Invalid time zone: ${place.tz}`);
        } else {
            safe.uboLog(logPrefix, `Time zone: ${tz}`);
            // Workers: blob: workers here, others in define-net.js
            spoofWorkers(buildWorkerPayload(
                [ proxyToStringFn, spoofTimezone, spoofWorkers, buildWorkerPayload ],
                [ `spoofTimezone(${JSON.stringify(place.tz)})` ]
            ));
        }
    }
    if ( place.hasCoords ) {
        spoofGeolocation(place.lat, place.lon, place.accuracy);
        safe.uboLog(logPrefix, `Location: ${place.label} (${place.lat}, ${place.lon}) +/-${place.accuracy}m`);
    }
}
registerScriptlet(geoSpoof, {
    name: 'geo.js',
    aliases: [
        'geolocation.js',
        'geo-spoof.js',
    ],
    dependencies: [
        buildWorkerPayload,
        proxyToStringFn,
        resolveGeoPlace,
        safeSelf,
        spoofGeolocation,
        spoofTimezone,
        spoofWorkers,
    ],
});
""")

apply(
    'geo: register scriptlet',
    'src/js/resources/scriptlets.js',
    "'./define-geo.js'",
    [(
        "import './create-html.js';\n",
        "import './create-html.js';\nimport './define-geo.js';\n",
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

print("\nAll patch4 changes applied.")
