# uBlockOrigin Define: `intent-fix`, `geo` and `ua` scriptlets

Three scriptlets that replace extensions. Write them in **My filters**, one line per site.

| Scriptlet | Replaces | What it does |
|---|---|---|
| `intent-fix` | Intent URL Fixer | Turns `intent://` URLs into normal web URLs |
| `geo` | GeoSpoof | Fakes geolocation, geolocation permission and time zone (also in Web Workers) |
| `ua` | User-Agent Switcher | Fakes the user agent in pages, Web Workers and request headers. Captcha pages are left alone. |

They work in any list, including My filters. No "trusted" setting is needed.

## Rules for all three

- Syntax: `site.com##+js(name, arg, arg, ...)`. Arguments are separated by commas.
- Quote an argument that contains a comma: `'Mozilla/5.0 (X11; Linux x86_64) ...'`.
- Filters need a hostname. A filter on `example.com` also covers `www.example.com` and other subdomains.
- To disable a line for one site, repeat it with `#@#` and the same arguments: `www.example.com#@#+js(ua, chrome, android)`.
- Use one `ua` and one `geo` filter per site. If several match, which one wins is not defined.
- Save My filters, then reload the page. Header changes (`ua`, `intent-fix` redirects) apply right after saving. Page-side changes apply on the next page load.
- Turning uBlock Origin off for a site (power button) turns these off there too.
- To check that a line works, open the logger. Each scriptlet logs what it did, for example `Spoofed as Mozilla/5.0 ...`.

---

## `intent-fix`

```
site.com##+js(intent-fix)
site.com##+js(intent-fix, any)
```

Android sites use `intent://host/path#Intent;scheme=https;package=com.android.chrome;end` to open Chrome. This converts it to `https://host/path`.

Converted by default: intents without a package, or with `package=com.android.chrome`. Intents for other apps (WhatsApp, Telegram, ...) are left alone. Add `any` to convert those too. The scheme comes from `scheme=` (default `https`).

Where it works:

| Place | How |
|---|---|
| Links | `<a href="intent://...">` is rewritten, also when added or changed later |
| Clicks | A click on an unpatched intent link goes to the web URL |
| `window.open()` | The URL is converted before opening |
| Redirects | `Location: intent://...` in HTTP 3xx responses is rewritten |
| Tabs | A tab navigating to `intent://...` is sent to the web URL (best effort) |

For redirects, the filter hostname is the site that sends the redirect (for example a short-link site), or the site of the page that triggered it.

Not covered: `location.href = "intent://..."` set by page scripts. Browsers do not allow pages to intercept that. Only the tab fallback can catch it.

---

## `geo`

```
site.com##+js(geo, <place>[, <city>][, options...])
```

Place, one of:

| Form | Meaning |
|---|---|
| `india` | A country. If it has several known locations, one is picked automatically. The pick is the same on every visit to that site. |
| `india, mumbai` | A city of that country |
| `mumbai` | A known city, any country |
| `28.6139, 77.2090` | Latitude, longitude. Used exactly. |
| *(none)* with `tz=...` | Only the time zone is spoofed |

Options:

| Option | Meaning |
|---|---|
| `tz=Asia/Kolkata` | Force the time zone (IANA name) |
| `acc=30` | Accuracy in meters. Default is about 20. |
| `random` | New random pick at every page load, instead of a stable one |
| `notz` | Do not spoof the time zone |

What is spoofed:

- `navigator.geolocation.getCurrentPosition()` and `watchPosition()` return the fake position. `watchPosition()` reports once.
- `navigator.permissions.query({name: 'geolocation'})` reports `granted`.
- Time zone: `Date` (getters, setters, constructor, `Date.parse`, `toString`, `getTimezoneOffset`), `Date.prototype.toLocale*String`, `Intl.DateTimeFormat`, `Temporal.Now`. The same is applied inside Web Workers (see below).

Details:

- The time zone comes from the place. For raw coordinates, it comes from the nearest known city within 1500 km, otherwise from the longitude (`Etc/GMT` zone, no daylight saving).
- Places taken from the built-in table get a stable offset of about 1 km, so coordinates are not the exact city center. Raw coordinates are used as given.
- Known countries and cities are listed at the end of this file. To add one, edit the `TABLE` list in `patch4_geo.py`.

Not covered: your IP address, WebRTC, `Accept-Language` and page language.

---

## `ua`

```
site.com##+js(ua, <token>[, <token>...])
```

Tokens, in any order:

| Token | Values |
|---|---|
| Browser | `chrome`, `edge`, `firefox`, `safari`, `opera`, `samsung`. Aliases: `chromium`, `brave`, `vivaldi` (chrome), `msedge` (edge). |
| System | `android`, `ios`, `ipad`, `windows`, `mac`, `linux`. Aliases: `mobile` (android), `desktop` (windows). |
| Version | A number such as `140`. For Safari, `26.4`. Or `version=140`. |
| Model | `model=Pixel 8`. Chrome on Android only. |
| Bot | `googlebot`, `bingbot` |
| Full string | A complete user agent. Must be quoted. The rest is derived from it. |
| `protect=host/path` | Keep the real user agent there too, in addition to the built-in list (see below). Can be repeated. |

If you give only a system, the browser is chosen for it (`safari` for `ios`, `ipad`, `mac`; `chrome` otherwise). If you give only a browser, the system defaults to `windows` (`android` for `samsung`, `mac` for `safari`). Combinations that do not exist fall back to the nearest valid one (for example `safari, windows` becomes Safari on Mac).

Default versions: Chrome 159, Edge 159, Firefox 162, Safari 27.2. Opera and Samsung Internet are approximate. Pass a version to override. To change the defaults for good, edit the `VER` table in `patch5_ua.py`.

What is spoofed:

- `navigator.userAgent`, `appVersion`, `platform`, `vendor`, `product`, `productSub`, `oscpu`, `buildID`. Properties the target browser does not have are removed.
- `navigator.userAgentData` (brands, `mobile`, `platform`, `getHighEntropyValues()`) for Chrome, Edge, Opera and Samsung profiles. It is removed for Firefox and Safari profiles.
- Request headers: `User-Agent`, and `Sec-CH-UA`, `Sec-CH-UA-Mobile`, `Sec-CH-UA-Platform` for Chromium profiles on HTTPS. This applies to every request made by pages of the site, including requests to other hosts, except to protected pages (see below).
- Inside Web Workers: `navigator.userAgent`, `appVersion`, `platform` and `userAgentData`, as supported by the worker scope.

Not covered: screen size, touch support, and Firefox's own privacy settings.

### Captcha and Cloudflare

Pages that must keep working always see your real browser, in the `User-Agent` header and in JavaScript (workers included), and requests to them keep the real header:

| Protected |
|---|
| `google.com/recaptcha`, `gstatic.com/recaptcha`, `recaptcha.net` |
| `challenges.cloudflare.com` (Turnstile and Cloudflare challenges) |
| `hcaptcha.com`, `arkoselabs.com`, `captcha-delivery.com` |
| `accounts.google.com`, `accounts.youtube.com`, `gitlab.com/users/sign_in` |

Entries cover subdomains. Add more with `protect=host/path`, for example `ua, chrome, android, protect=shop.example/login`.

Filters only affect the sites you list, so a captcha frame from another host is never spoofed unless you write a filter for it.

What a user agent cannot fix:

- Cloudflare's "Just a moment..." page runs on the site itself, so it sees the spoofed user agent.
- Sites behind Cloudflare, and bot detection in general, compare the user agent with things a filter cannot change: the TLS and HTTP/2 fingerprint, and how the JavaScript engine behaves. Firefox pretending to be Chrome often fails or loops there.
- Prefer a profile from the same engine: `ua, firefox, windows`, `ua, firefox, linux` or `ua, firefox, mac`, with a version close to your real one. Use Chrome, Edge or Safari profiles on sites that do not run such checks.
- If a site gets stuck in a challenge, turn the line off for it: `site.example#@#+js(ua, ...)` with the same arguments.

---

## Web Workers

`geo` (time zone) and `ua` also cover Web Workers, because sites can read both from inside a worker.

| Worker script | How |
|---|---|
| Loaded from a URL | The spoofing code is added in front of the worker script while it downloads. Covers dedicated, shared and service workers. Firefox only. |
| Created from a `blob:` URL | The page-side code adds it in front of the script. |
| Created by another worker | Same two cases, inside the worker. |

Limits:

- Only workers of the sites you list. Worker scripts are same-origin with their page, so this matches the page's filter.
- `data:` URL workers are not patched.
- A worker script served straight from the browser cache, without a network request, may not be patched. A reload that bypasses the cache fixes that.
- The code is added before the first line of the worker, so a `"use strict"` at the top of the worker script no longer applies.
- Nothing is added to a site while uBlock Origin is off for it.

---

## Examples

```
! Short-link site that redirects to intent:// URLs
short-links.example##+js(intent-fix)

! Also convert intents aimed at other apps
share.example##+js(intent-fix, any)

! Pretend to be in India, one location picked automatically
shop.example##+js(geo, india)

! A specific city
shop.example##+js(geo, india, mumbai)

! Exact coordinates, 50 m accuracy
maps.example##+js(geo, 28.6139, 77.2090, acc=50)

! New random Japanese city at every page load
news.example##+js(geo, japan, random)

! Only the time zone
clock.example##+js(geo, tz=Asia/Dhaka)

! Coordinates, but keep the real time zone
weather.example##+js(geo, france, notz)

! Chrome on Android
m.example##+js(ua, chrome, android)

! Firefox 140 on Linux
old.example##+js(ua, firefox, linux, 140)

! Safari on iPhone
apple.example##+js(ua, safari, ios)

! Desktop Edge
work.example##+js(ua, edge, windows)

! Pixel 8
phone.example##+js(ua, chrome, android, model=Pixel 8)

! Keep the real user agent on a login page of the same site
bank.example##+js(ua, chrome, android, protect=bank.example/login)

! Same-engine profile, the safest choice behind Cloudflare
protected.example##+js(ua, firefox, windows)

! Search engine crawler
paywall.example##+js(ua, googlebot)

! Full user agent string, quoted because it has commas
custom.example##+js(ua, 'Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0.0.0 Mobile Safari/537.36')

! All three on one site: Indian Chrome on Android, with intent links fixed
combo.example##+js(ua, chrome, android)
combo.example##+js(geo, india)
combo.example##+js(intent-fix)

! Turn the ua line off on one subdomain
www.m.example#@#+js(ua, chrome, android)
```

---

## Known countries and cities

Use a country name or alias with `geo`. Spaces and underscores in names are read as `-`, and case does not matter, so `United States`, `united_states` and `us` are the same.

| Country | Aliases | Cities |
|---|---|---|
| `india` | `in` | New Delhi, Mumbai, Bengaluru, Chennai, Kolkata, Hyderabad, Pune, Ahmedabad |
| `united-states` | `us`, `usa`, `america`, `united-states-of-america` | New York, Los Angeles, Chicago, Houston, Phoenix, Seattle, Miami, Denver, San Francisco, Atlanta |
| `united-kingdom` | `uk`, `gb`, `britain`, `england`, `great-britain` | London, Manchester, Birmingham, Edinburgh, Glasgow |
| `canada` | `ca` | Toronto, Vancouver, Montreal, Calgary, Ottawa |
| `australia` | `au` | Sydney, Melbourne, Brisbane, Perth, Adelaide |
| `germany` | `de` | Berlin, Munich, Frankfurt, Hamburg, Cologne |
| `france` | `fr` | Paris, Lyon, Marseille, Toulouse |
| `netherlands` | `nl`, `holland` | Amsterdam, Rotterdam, The Hague, Utrecht |
| `spain` | `es` | Madrid, Barcelona, Valencia, Seville |
| `italy` | `it` | Rome, Milan, Naples, Turin |
| `sweden` | `se` | Stockholm, Gothenburg, Malmo |
| `norway` | `no` | Oslo, Bergen |
| `switzerland` | `ch` | Zurich, Geneva, Bern |
| `poland` | `pl` | Warsaw, Krakow, Gdansk |
| `ireland` | `ie` | Dublin, Cork |
| `portugal` | `pt` | Lisbon, Porto |
| `austria` | `at` | Vienna, Salzburg |
| `belgium` | `be` | Brussels, Antwerp |
| `denmark` | `dk` | Copenhagen, Aarhus |
| `finland` | `fi` | Helsinki, Tampere |
| `czechia` | `cz`, `czech-republic` | Prague, Brno |
| `romania` | `ro` | Bucharest, Cluj-Napoca |
| `greece` | `gr` | Athens, Thessaloniki |
| `hungary` | `hu` | Budapest, Debrecen |
| `ukraine` | `ua` | Kyiv, Lviv |
| `russia` | `ru` | Moscow, Saint Petersburg, Novosibirsk, Yekaterinburg |
| `turkey` | `tr`, `turkiye` | Istanbul, Ankara, Izmir |
| `israel` | `il` | Tel Aviv, Jerusalem, Haifa |
| `uae` | `ae`, `united-arab-emirates` | Dubai, Abu Dhabi, Sharjah |
| `saudi-arabia` | `sa`, `ksa` | Riyadh, Jeddah, Mecca, Dammam |
| `qatar` | `qa` | Doha |
| `egypt` | `eg` | Cairo, Alexandria, Giza |
| `morocco` | `ma` | Casablanca, Rabat, Marrakesh |
| `south-africa` | `za` | Johannesburg, Cape Town, Durban, Pretoria |
| `nigeria` | `ng` | Lagos, Abuja, Kano |
| `kenya` | `ke` | Nairobi, Mombasa |
| `japan` | `jp` | Tokyo, Osaka, Kyoto, Yokohama, Sapporo |
| `south-korea` | `kr`, `korea` | Seoul, Busan, Incheon |
| `china` | `cn` | Beijing, Shanghai, Shenzhen, Guangzhou, Chengdu |
| `hong-kong` | `hk` | Hong Kong |
| `taiwan` | `tw` | Taipei, Kaohsiung |
| `singapore` | `sg` | Singapore |
| `malaysia` | `my` | Kuala Lumpur, George Town, Johor Bahru |
| `indonesia` | `id` | Jakarta, Surabaya, Denpasar, Medan |
| `thailand` | `th` | Bangkok, Chiang Mai, Phuket |
| `vietnam` | `vn` | Ho Chi Minh City, Hanoi, Da Nang |
| `philippines` | `ph` | Manila, Cebu City, Davao |
| `pakistan` | `pk` | Karachi, Lahore, Islamabad, Rawalpindi |
| `bangladesh` | `bd` | Dhaka, Chittagong, Khulna, Sylhet |
| `sri-lanka` | `lk` | Colombo, Kandy |
| `nepal` | `np` | Kathmandu, Pokhara |
| `new-zealand` | `nz` | Auckland, Wellington, Christchurch |
| `brazil` | `br` | Sao Paulo, Rio de Janeiro, Brasilia, Salvador, Manaus |
| `argentina` | `ar` | Buenos Aires, Cordoba, Rosario |
| `chile` | `cl` | Santiago, Valparaiso |
| `colombia` | `co` | Bogota, Medellin, Cali |
| `peru` | `pe` | Lima, Cusco |
| `mexico` | `mx` | Mexico City, Guadalajara, Monterrey, Cancun, Tijuana |
