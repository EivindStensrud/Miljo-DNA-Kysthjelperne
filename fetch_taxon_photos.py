#!/usr/bin/env python3
"""
fetch_taxon_photos.py  -  one small photo per species for the website, with photographer and licence.

USAGE
    (MAIN script, like fetch_taxon_names.py. Run fetch_taxon_names.py first: the species list is taken from
     docs/taxon_names.csv.)

    python fetch_taxon_photos.py                   look up photos for species that have none yet
    python fetch_taxon_photos.py --retry           also try again for species where nothing was found before
    python fetch_taxon_photos.py --recheck         look everything up again (your own photos are kept)
    python fetch_taxon_photos.py --allow-nc        also accept "non-commercial" licences (CC BY-NC ...)
    python fetch_taxon_photos.py --test-sources    only check which sources can be reached

CHECKING THE PHOTOS  (wrong species, an animal being eaten, a photo of paper notes ...)
    1. python fetch_taxon_photos.py --review       writes photo_review.html (in this folder) without looking anything up.
       Open it in the browser, click every photo that is not good enough, then press "Copy command".
    2. Paste the command in the terminal. It looks like:
       python fetch_taxon_photos.py --reject "Gadus morhua" "Ciona intestinalis"
       Each rejected photo is written to photos_rejected.txt (never used again, also not after --recheck), and the
       script looks for another photo of that species, trying Wikimedia Commons first (those photos are chosen by
       people, so they are usually good), then Norway, then Sweden.
    3. Open photo_review.html again (it is rewritten after every run) and repeat until you are happy.
    No good photo exists:  --block "Name"   (the species gets no photo)       undo:  --unblock "Name"
    Your own photo:        photos_manual/ (see below) always wins.
    To allow a rejected photo again, delete its line in photos_rejected.txt.

SOURCES  (in this order; only openly licensed photos: CC0, public domain, CC BY, CC BY-SA)
    0. YOUR OWN photos: put the file in  photos_manual/  named after the species, e.g.
       photos_manual/Gadus morhua.jpg   (jpg/png/webp, any size). Then fill in photographer and licence for that
       species in docs/taxon_photos.csv (columns photographer, license). Your photos always win.
    1. Photos from Norwegian observations (Artsobservasjoner, iNaturalist ...) via GBIF   status gbif_no
    2. Photos from Swedish observations (Artportalen ...) via GBIF                         status gbif_se
    3. Wikimedia Commons (the photo on the species' Wikidata item)                         status commons
    4. iNaturalist: the photos chosen for the species page                                 status inat
    5. Observations from other European countries via GBIF (Denmark, UK, Germany ...)    status gbif_world
    Nothing found: status none (asked again with --retry). Network problem: status error (asked again next run).

    Taxa above species level (a genus, a family) get a photo of one species in that group; the website says so.
    Hits that can be several species (LCA "A / B") get a photo of one of them; the website says so as well.
    Most iNaturalist photos are "non-commercial" (CC BY-NC): they are only used with --allow-nc.

OUTPUT
    docs/img/species/<name>.jpg    small square photo (160 x 160 px, about 5-10 KB), shown at 40 x 40 px
    docs/taxon_photos.csv          taxon; file; photographer; license; license_url; source; source_url; note; status; checked
    docs/photo_credits.html        a page that lists every photo with photographer and licence (linked from the site)

    Photos from GBIF/Commons are someone's work: the credit line is required by the licence. Do not remove it.
    A photo that is wrong: see CHECKING THE PHOTOS above.

NEEDS  Pillow (pip install pillow; included in Anaconda).
"""
import argparse
import csv
import html
import io
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import json
from collections import Counter
from datetime import date
from pathlib import Path

import kyst_common as kc

try:
    from PIL import Image, ImageOps
    Image.MAX_IMAGE_PIXELS = 250_000_000                      # some observation photos are very large originals
except ImportError:                                           # checked in main()
    Image = None

DELIM = ";"
COLS = ["taxon", "scientific_name", "file", "photographer", "license", "license_url", "source", "source_url", "note",
        "status", "checked"]
GBIF = "https://api.gbif.org/v1"
WIKIDATA = "https://www.wikidata.org/w/api.php"
COMMONS = "https://commons.wikimedia.org/w/api.php"
INAT = "https://api.inaturalist.org/v1"
GBIF_PAGES = 4                                                # up to 4 x 50 observations per country and query
NEARBY = ["DK", "FI", "IS", "GB", "IE", "DE", "NL", "BE", "FR", "PL", "EE", "LV", "LT", "FO", "ES", "PT"]  # other countries
HEADERS = {"User-Agent": "kysthjelperne-dashboard/1.1 (University of Oslo citizen science; https://folkeforskning.uiocloud.no)",
           "Accept": "application/json, */*;q=0.5"}
THUMB = 160                                                   # pixels (shown at 40 px: sharp on high-resolution screens)
MAX_DOWNLOAD = 25 * 1024 * 1024
IMG_DIR = kc.DOCS_DIR / "img" / "species"
MANUAL_DIR = kc.HOME_DIR / "photos_manual"
REJECT_FILE = kc.HOME_DIR / "photos_rejected.txt"            # photos you turned down (kept in git: the choice is remembered)
REVIEW_FILE = kc.HOME_DIR / "photo_review.html"               # local page for checking the photos (not published)
KEEP = ("manual", "blocked")


def nfc(s):
    return unicodedata.normalize("NFC", s or "")


def slug(name):
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    return re.sub(r"[^A-Za-z0-9]+", "_", s).strip("_") or "taxon"


# ---- licences ---------------------------------------------------------------------------------------------------
def licence(text):
    """Licence text or URL -> (short name, url) or (None, None) if it is not open enough.
    Accepts CC0, public domain, CC BY, CC BY-SA (any version); CC BY-NC(-SA) only with --allow-nc; never ND."""
    t = str(text or "").strip()
    low = t.lower()
    if not low:
        return None, None
    if "publicdomain/zero" in low or re.search(r"\bcc0\b", low) or "cc-zero" in low:
        return "CC0", "https://creativecommons.org/publicdomain/zero/1.0/"
    if "publicdomain/mark" in low or "public domain" in low or low in ("pd", "pdm"):
        return "Public domain", "https://creativecommons.org/publicdomain/mark/1.0/"
    m = re.search(r"licenses/([a-z\-]+)/(\d\.\d)", low)
    if m:
        kind, ver = m.group(1), m.group(2)
    else:
        m = re.search(r"cc[\s_-]*(by(?:[\s_-]*(?:nc|sa|nd))*)[\s_-]*(\d\.\d)?", low)
        if not m:
            return None, None
        kind, ver = re.sub(r"[\s_]+", "-", m.group(1)), m.group(2) or "4.0"
    kind = kind.replace("--", "-")
    if "nd" in kind.split("-"):
        return None, None
    if "nc" in kind.split("-") and not ALLOW_NC:
        return None, None
    return f"CC {kind.upper()} {ver}", f"https://creativecommons.org/licenses/{kind}/{ver}/"


ALLOW_NC = False


# ---- network ----------------------------------------------------------------------------------------------------
class Http:
    def __init__(self, delay=0.3):
        self.delay, self.dead = delay, {}

    def get(self, url, binary=False, timeout=40):
        host = urllib.parse.urlparse(url).netloc
        if host in self.dead:
            return None, self.dead[host]
        last = None
        for i in range(3):
            try:
                with urllib.request.urlopen(urllib.request.Request(url, headers=HEADERS), timeout=timeout) as r:
                    raw = r.read(MAX_DOWNLOAD + 1)
                    if self.delay:
                        time.sleep(self.delay)
                    if binary:
                        return (None, "file too large") if len(raw) > MAX_DOWNLOAD else (raw, None)
                    return (json.loads(raw.decode("utf-8")) if raw.strip() else {}), None
            except urllib.error.HTTPError as e:
                if e.code in (404, 410):
                    return ({} if not binary else None), (None if not binary else "HTTP 404")
                last = f"HTTP {e.code}"
                if e.code in (401, 403) and not binary:
                    self.dead[host] = f"{last} (refused)"
                    return None, self.dead[host]
                if e.code in (401, 403):
                    return None, last
            except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as e:
                last = str(getattr(e, "reason", e))
            time.sleep(1.5 * (i + 1))
        return None, last


# ---- images -----------------------------------------------------------------------------------------------------
def make_thumb(data, dest):
    """Any image bytes -> square JPEG thumbnail. Returns an error text or None."""
    try:
        im = Image.open(io.BytesIO(data))
        if im.width * im.height > 250_000_000:
            return "image too large"
        im.draft("RGB", (THUMB * 2, THUMB * 2))           # JPEG: decode at a reduced size (faster, less memory)
        im = ImageOps.exif_transpose(im)
        if im.mode not in ("RGB", "L"):
            bg = Image.new("RGB", im.size, (255, 255, 255))
            bg.paste(im.convert("RGBA"), mask=im.convert("RGBA").getchannel("A"))
            im = bg
        im = ImageOps.fit(im.convert("RGB"), (THUMB, THUMB), Image.LANCZOS, centering=(0.5, 0.45))
        dest.parent.mkdir(parents=True, exist_ok=True)
        im.save(dest, "JPEG", quality=80, optimize=True, progressive=True)
        return None
    except Exception as e:                                    # a broken or unsupported image: try the next one
        return f"image could not be read ({e.__class__.__name__})"


# ---- sources ----------------------------------------------------------------------------------------------------
def gbif_match(http, name):
    m, err = http.get(f"{GBIF}/species/match?" + urllib.parse.urlencode({"name": name, "strict": "true"}))
    if err:
        return None, err
    if not isinstance(m, dict) or m.get("matchType") != "EXACT" or not m.get("usageKey"):
        return {}, None
    return {"key": m.get("acceptedUsageKey") or m["usageKey"], "rank": str(m.get("rank", "")).lower()}, None


def gbif_photo(http, match, country):
    """Openly licensed still images from observations in `country` (None = other European countries, NEARBY)."""
    lic = ["CC0_1_0", "CC_BY_4_0"] + (["CC_BY_NC_4_0"] if ALLOW_NC else [])
    base = {"taxonKey": match["key"], "mediaType": "StillImage", "limit": 50, "license": lic}
    base["country"] = country or NEARBY
    errs, seen = [], set()
    for extra in ({"basisOfRecord": "HUMAN_OBSERVATION"}, {}):
        for page in range(GBIF_PAGES):
            q, err = http.get(f"{GBIF}/occurrence/search?" + urllib.parse.urlencode({**base, **extra, "offset": 50 * page}, doseq=True))
            if err:
                errs.append(err)
                break
            for occ in (q or {}).get("results", []):
                if occ.get("key") in seen:
                    continue
                seen.add(occ.get("key"))
                for md in occ.get("media", []) or []:
                    if md.get("type") != "StillImage" or not md.get("identifier"):
                        continue
                    if md.get("format") and "image" not in str(md.get("format")):
                        continue
                    short, url = licence(md.get("license") or occ.get("license"))
                    if not short:
                        continue
                    who = md.get("creator") or md.get("rightsHolder") or occ.get("recordedBy") or "unknown photographer"
                    yield {"url": md["identifier"], "photographer": str(who)[:120], "license": short, "license_url": url,
                           "source": f"GBIF ({ {'NO': 'Norway', 'SE': 'Sweden'}.get(country, occ.get('country') or 'other countries') }): {occ.get('datasetName') or occ.get('institutionCode') or ''}".strip(": "),
                           "source_url": f"https://www.gbif.org/occurrence/{occ.get('key')}",
                           "species": occ.get("species") or occ.get("scientificName") or ""}, None
            if (q or {}).get("endOfRecords", True):
                break
    if errs:
        yield None, errs[0]


def inat_photo(http, name):
    """Photos chosen for the species page on iNaturalist (best first). Most are CC BY-NC (needs --allow-nc)."""
    q, err = http.get(f"{INAT}/taxa?" + urllib.parse.urlencode({"q": name, "is_active": "true", "per_page": 10}))
    if err:
        yield None, err
        return
    hit = next((t for t in (q or {}).get("results", []) if str(t.get("name", "")).lower() == name.lower()), None)
    if not hit:
        return
    time.sleep(1)                                             # iNaturalist asks for at most ~1 request per second
    full, err = http.get(f"{INAT}/taxa/{hit['id']}")
    if err:
        yield None, err
        return
    taxon = ((full or {}).get("results") or [hit])[0]
    photos = [tp.get("photo") or {} for tp in taxon.get("taxon_photos") or []] or [taxon.get("default_photo") or {}]
    for ph in photos:
        short, url = licence(ph.get("license_code"))
        if not short or not ph.get("url"):
            continue
        who = re.sub(r"^\(c\)\s*", "", str(ph.get("attribution") or "")).split(",")[0].strip() or "unknown photographer"
        yield {"url": ph.get("medium_url") or ph["url"].replace("/square.", "/medium."), "photographer": who[:120],
               "license": short, "license_url": url, "source": "iNaturalist",
               "source_url": f"https://www.inaturalist.org/photos/{ph.get('id')}", "species": taxon.get("name") or name}, None


def wikidata_items(http, name):
    """Wikidata items whose taxon name (P225) is exactly `name`. -> (list of Q-ids, error)."""
    q, err = http.get(f"{WIKIDATA}?" + urllib.parse.urlencode(
        {"action": "query", "list": "search", "srsearch": f'haswbstatement:"P225={name}"', "format": "json", "srlimit": 3}))
    if err:
        return [], err
    ids = [h["title"] for h in (q or {}).get("query", {}).get("search", []) if h.get("title")]
    if ids:
        return ids, None
    # fallback: ordinary search, then keep only items whose taxon name really is `name`
    q, err = http.get(f"{WIKIDATA}?" + urllib.parse.urlencode(
        {"action": "wbsearchentities", "search": name, "language": "en", "type": "item", "limit": 5, "format": "json"}))
    if err:
        return [], err
    for hit in (q or {}).get("search", []):
        c, err = http.get(f"{WIKIDATA}?" + urllib.parse.urlencode({"action": "wbgetclaims", "entity": hit["id"], "property": "P225", "format": "json"}))
        if err:
            return ids, err
        names = [x.get("mainsnak", {}).get("datavalue", {}).get("value") for x in (c or {}).get("claims", {}).get("P225", [])]
        if name in names:
            ids.append(hit["id"])
    return ids, None


def commons_photo(http, name):
    ids, err = wikidata_items(http, name)
    if err and not ids:
        yield None, err
        return
    for qid in ids:
        c, err = http.get(f"{WIKIDATA}?" + urllib.parse.urlencode({"action": "wbgetclaims", "entity": qid, "property": "P18", "format": "json"}))
        if err:
            yield None, err
            return
        for claim in (c or {}).get("claims", {}).get("P18", []):
            fname = claim.get("mainsnak", {}).get("datavalue", {}).get("value")
            if not fname:
                continue
            info, err = http.get(f"{COMMONS}?" + urllib.parse.urlencode({"action": "query", "titles": f"File:{fname}",
                                 "prop": "imageinfo", "iiprop": "url|extmetadata", "iiurlwidth": 400, "format": "json"}))
            if err:
                yield None, err
                return
            for page in (info or {}).get("query", {}).get("pages", {}).values():
                ii = (page.get("imageinfo") or [{}])[0]
                meta = ii.get("extmetadata", {})
                short, url = licence((meta.get("LicenseUrl") or {}).get("value") or (meta.get("LicenseShortName") or {}).get("value"))
                if not short:
                    continue
                artist = re.sub(r"<[^>]+>", "", html.unescape((meta.get("Artist") or {}).get("value", ""))).strip() or "unknown"
                yield {"url": ii.get("thumburl") or ii.get("url"), "photographer": artist[:120], "license": short,
                       "license_url": url, "source": "Wikimedia Commons", "source_url": ii.get("descriptionurl", ""),
                       "species": name}, None


# ---- CSV ---------------------------------------------------------------------------------------------------------
def read_csv(path):
    rows = {}
    if Path(path).exists():
        with open(path, encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f, delimiter=DELIM):
                if r.get("taxon"):
                    rows[nfc(r["taxon"])] = {c: nfc(r.get(c, "")) for c in COLS}
    return rows


def write_csv(path, rows):
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COLS, delimiter=DELIM)
        w.writeheader()
        for k in sorted(rows, key=str.lower):
            w.writerow(rows[k])


def write_credits(path, rows, names):
    items = []
    for r in sorted(rows.values(), key=lambda r: r["scientific_name"].lower()):
        if not r["file"] or r["status"] in ("none", "error", "blocked", ""):
            continue
        n = names.get(r["taxon"], {})
        common = " / ".join(x for x in (n.get("norwegian_name", ""), n.get("english_name", "")) if x)
        lic = f'<a href="{html.escape(r["license_url"])}">{html.escape(r["license"])}</a>' if r["license_url"] else html.escape(r["license"] or "")
        src = f'<a href="{html.escape(r["source_url"])}">{html.escape(r["source"])}</a>' if r["source_url"] else html.escape(r["source"])
        note = f' <span class="n">{html.escape(r["note"])}</span>' if r["note"] else ""
        items.append(f'<li><img src="{html.escape(r["file"])}" alt="" loading="lazy" width="40" height="40">'
                     f'<div><i>{html.escape(r["scientific_name"])}</i>{" – " + html.escape(common) if common else ""}{note}<br>'
                     f'<span class="c">Photo / Foto: {html.escape(r["photographer"] or "unknown")} · {lic} · {src}</span></div></li>')
    page = f"""<!DOCTYPE html>
<html lang="nb"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Bildekreditering / Photo credits – Kysthjelperne</title>
<style>
body{{font-family:system-ui,sans-serif;background:#0f172a;color:#e2e8f0;margin:0;padding:24px;max-width:900px}}
a{{color:#86A4F7}} h1{{font-size:20px}} p{{font-size:14px;color:#94a3b8}}
ul{{list-style:none;padding:0}} li{{display:flex;gap:12px;align-items:center;padding:6px 0;border-bottom:1px solid #1e293b;font-size:14px}}
img{{border-radius:6px;object-fit:cover;flex-shrink:0}} .c{{font-size:12px;color:#94a3b8}} .n{{font-size:12px;color:#FEA11B}}
</style></head><body>
<h1>Bildekreditering / Photo credits</h1>
<p>Artsbildene på <a href="./">Kysthjelperne-siden</a> er tatt av fotografene under og brukes etter lisensen som er oppgitt.
The species photos on the <a href="./">Kysthjelperne site</a> were taken by the photographers below and are used under the licence given.
Bildene er beskåret og forminsket / The photos are cropped and scaled down. {len(items)} photos, updated {date.today().isoformat()}.</p>
<ul>
{chr(10).join(items)}
</ul></body></html>
"""
    Path(path).write_text(page, encoding="utf-8")


# ---- rejected photos ---------------------------------------------------------------------------------------------
def read_rejects():
    """photos_rejected.txt -> {scientific name (lower case): {source_url, ...}}"""
    out = {}
    if REJECT_FILE.exists():
        for line in REJECT_FILE.read_text(encoding="utf-8").splitlines():
            if not line.strip() or line.lstrip().startswith("#") or DELIM not in line:
                continue
            name, url = (x.strip() for x in line.split(DELIM, 1))
            if name and url:
                out.setdefault(nfc(name).lower(), set()).add(url)
    return out


def add_reject(name, url):
    new = not REJECT_FILE.exists()
    with open(REJECT_FILE, "a", encoding="utf-8") as f:
        if new:
            f.write("# Photos that were turned down in photo_review.html (written by fetch_taxon_photos.py --reject).\n"
                    "# They are never used again. Delete a line to allow that photo again.\n"
                    "# scientific name;photo page\n")
        f.write(f"{name}{DELIM}{url}\n")


def write_review(path, rows, names, rejects):
    """A local page with every photo at full thumbnail size: click the bad ones, copy the command."""
    cards = []
    for r in sorted(rows.values(), key=lambda r: r["scientific_name"].lower()):
        if not r["file"]:
            continue
        n = names.get(r["taxon"], {})
        common = " / ".join(x for x in (n.get("norwegian_name", ""), n.get("english_name", "")) if x)
        own = r["status"] == "manual"
        src = html.escape({"gbif_no": "GBIF Norway", "gbif_se": "GBIF Sweden", "commons": "Commons", "inat": "iNaturalist",
                           "gbif_world": r["source"].split(":")[0]}.get(r["status"], r["source"] or r["status"]))
        link = f' <a href="{html.escape(r["source_url"])}" target="_blank" rel="noopener">open</a>' if r["source_url"] else ""
        nrej = len(rejects.get(r["scientific_name"].lower(), ()))
        cards.append(
            f'<div class="card{" own" if own else ""}" data-name="{html.escape(r["scientific_name"])}" data-src="{html.escape(r["status"])}">'
            f'<img src="docs/{html.escape(r["file"])}?v={html.escape(r["checked"])}" alt="" loading="lazy">'
            f'<div class="t"><i>{html.escape(r["scientific_name"])}</i><br><span>{html.escape(common)}</span>'
            f'{"<br><b>" + html.escape(r["note"]) + "</b>" if r["note"] else ""}'
            f'<br><small>{"own photo" if own else src}{link}{f" · {nrej} rejected before" if nrej else ""}</small></div></div>')
    no_photo = sorted(r["scientific_name"] for r in rows.values() if not r["file"] and r["status"] in ("none", "blocked"))
    page = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>Check the species photos</title>
<style>
body{{font-family:system-ui,sans-serif;background:#0f172a;color:#e2e8f0;margin:0;padding:16px 20px 90px}}
h1{{font-size:20px;margin:0 0 4px}} p{{color:#94a3b8;font-size:14px;margin:4px 0 12px;max-width:900px}} a{{color:#86A4F7}}
.grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(170px,1fr));gap:10px}}
.card{{background:#1e293b;border:3px solid transparent;border-radius:10px;padding:6px;cursor:pointer;font-size:12px}}
.card img{{width:100%;aspect-ratio:1;object-fit:cover;border-radius:6px;display:block}}
.card .t{{padding:4px 2px 0;line-height:1.35}} .card span{{color:#cbd5e1}} .card small{{color:#94a3b8}} .card b{{color:#FEA11B;font-weight:500}}
.card.bad{{border-color:#ef4444;background:#3b1d24}} .card.bad img{{opacity:.45}}
.card.own{{cursor:default;opacity:.8}}
.bar{{position:fixed;left:0;right:0;bottom:0;background:#020617;border-top:1px solid #334155;padding:10px 20px;display:flex;gap:10px;align-items:center;flex-wrap:wrap}}
.bar code{{flex:1;min-width:300px;background:#1e293b;padding:8px;border-radius:6px;font-size:12px;white-space:nowrap;overflow-x:auto}}
button,input{{font:inherit;font-size:13px;border-radius:6px;border:1px solid #475569;background:#1e293b;color:#e2e8f0;padding:6px 10px}}
button{{cursor:pointer}} button.main{{background:#2563eb;border-color:#2563eb}}
</style></head><body>
<h1>Check the species photos</h1>
<p>{len(cards)} photos. Click every photo that is not good enough (wrong species, an animal being eaten, paper notes,
nothing recognisable ...). Then press <b>Copy command</b> and paste it in the terminal: the script finds another photo
for those species. <b>Block</b> instead gives the species no photo at all. Your own photos (photos_manual/) cannot be
rejected here: replace the file instead. Your clicks are remembered in this browser until the script runs again.</p>
<p><input id="q" placeholder="Search a name ..."> <label><input type="checkbox" id="onlyBad"> only show clicked</label></p>
<div class="grid" id="grid">
{chr(10).join(cards)}
</div>
{"<p style='margin-top:20px'>No photo: " + html.escape(", ".join(no_photo)) + "</p>" if no_photo else ""}
<div class="bar"><span id="n">0 clicked</span><code id="cmd">Click the photos you want replaced.</code>
<button class="main" id="copy">Copy command</button><button id="block">Copy as block</button><button id="clear">Clear</button></div>
<script>
const KEY = 'kyst_photo_review', BUILD = '{time.strftime("%Y%m%d%H%M%S")}';   // new run = new photos: start with no clicks
let bad = new Set();
try {{ const s = JSON.parse(localStorage.getItem(KEY) || '{{}}'); if (s.build === BUILD) bad = new Set(s.names); }} catch (e) {{}}
const cards = [...document.querySelectorAll('.card')];
const q = s => '"' + s.replace(/"/g, '') + '"';
function cmd(flag) {{ return bad.size ? 'python fetch_taxon_photos.py ' + flag + ' ' + [...bad].sort().map(q).join(' ') : ''; }}
function draw() {{
  const names = new Set(cards.map(c => c.dataset.name));
  bad = new Set([...bad].filter(n => names.has(n)));
  cards.forEach(c => c.classList.toggle('bad', bad.has(c.dataset.name)));
  document.getElementById('n').textContent = bad.size + ' clicked';
  document.getElementById('cmd').textContent = cmd('--reject') || 'Click the photos you want replaced.';
  try {{ localStorage.setItem(KEY, JSON.stringify({{ build: BUILD, names: [...bad] }})); }} catch (e) {{}}
  filter();
}}
function filter() {{
  const s = document.getElementById('q').value.toLowerCase(), only = document.getElementById('onlyBad').checked;
  cards.forEach(c => c.style.display = (!s || c.textContent.toLowerCase().includes(s)) && (!only || bad.has(c.dataset.name)) ? '' : 'none');
}}
cards.forEach(c => c.addEventListener('click', e => {{
  if (e.target.tagName === 'A' || c.classList.contains('own')) return;
  bad.has(c.dataset.name) ? bad.delete(c.dataset.name) : bad.add(c.dataset.name); draw();
}}));
async function copy(text, btn) {{
  if (!text) return;
  try {{ await navigator.clipboard.writeText(text); }}
  catch (e) {{ const r = document.createRange(); r.selectNodeContents(document.getElementById('cmd')); getSelection().removeAllRanges(); getSelection().addRange(r); document.execCommand('copy'); }}
  const old = btn.textContent; btn.textContent = 'Copied'; setTimeout(() => btn.textContent = old, 1200);
}}
document.getElementById('copy').onclick = e => copy(cmd('--reject'), e.target);
document.getElementById('block').onclick = e => copy(cmd('--block'), e.target);
document.getElementById('clear').onclick = () => {{ bad.clear(); draw(); }};
document.getElementById('q').oninput = filter; document.getElementById('onlyBad').onchange = filter;
draw();
</script></body></html>
"""
    Path(path).write_text(page, encoding="utf-8")


# ---- main --------------------------------------------------------------------------------------------------------
def first_photo(http, sources, turned_down, dest, errs):
    """Go through the sources in order; the first photo that downloads and converts wins -> (status, cand, dest)."""
    for status, gen in sources:
        for cand, err in gen:
            if err:
                errs.append(f"{status}: {err}")
                break
            if cand["source_url"] in turned_down:
                continue
            data, err = http.get(cand["url"], binary=True)
            if err or make_thumb(data, dest):
                continue                                          # that file could not be used: try the next photo
            return status, cand, dest
    return None


def test_sources(http):
    print("Checking the sources with 'Gadus morhua' ...")
    m, err = gbif_match(http, "Gadus morhua")
    print("  GBIF species match:", m if not err else f"NOT AVAILABLE - {err}")
    if m:
        c, err = next(gbif_photo(http, m, "NO"), (None, "no photo"))
        print("  GBIF photo (Norway):", (c or {}).get("license") and f"{c['license']} by {c['photographer']}" or f"NOT AVAILABLE - {err}")
    c, err = next(commons_photo(http, "Gadus morhua"), (None, "no photo"))
    print("  Wikimedia Commons:  ", (c or {}).get("license") and f"{c['license']} by {c['photographer']}" or f"NOT AVAILABLE - {err}")
    c, err = next(inat_photo(http, "Gadus morhua"), (None, "no open photo (try --allow-nc)"))
    print("  iNaturalist:        ", (c or {}).get("license") and f"{c['license']} by {c['photographer']}" or f"NOT AVAILABLE - {err}")


def main():
    global ALLOW_NC
    ap = argparse.ArgumentParser(description="Small, openly licensed species photos for the website.")
    ap.add_argument("--names", default=str(kc.DOCS_DIR / "taxon_names.csv"))
    ap.add_argument("--photos", default=str(kc.DOCS_DIR / "taxon_photos.csv"))
    ap.add_argument("--retry", action="store_true", help="also try again where nothing was found")
    ap.add_argument("--recheck", action="store_true", help="look everything up again (own photos and blocked kept)")
    ap.add_argument("--allow-nc", action="store_true", help="also accept non-commercial licences")
    ap.add_argument("--no-sweden", action="store_true")
    ap.add_argument("--no-commons", action="store_true")
    ap.add_argument("--no-inat", action="store_true")
    ap.add_argument("--no-world", action="store_true", help="do not look at observations from other European countries")
    ap.add_argument("--delay", type=float, default=0.3)
    ap.add_argument("--limit", type=int, default=0, help="only this many lookups (for a test run)")
    ap.add_argument("--test-sources", action="store_true")
    ap.add_argument("--review", action="store_true", help="only write photo_review.html (no lookups)")
    ap.add_argument("--reject", nargs="+", metavar="NAME", default=[], help="turn down the current photo of these species and find another")
    ap.add_argument("--block", nargs="+", metavar="NAME", default=[], help="give these species no photo")
    ap.add_argument("--unblock", nargs="+", metavar="NAME", default=[], help="look for a photo again for these blocked species")
    args = ap.parse_args()
    ALLOW_NC = args.allow_nc
    http = Http(args.delay)
    if args.test_sources:
        return test_sources(http)
    if Image is None:
        sys.exit("ERROR: this script needs Pillow:  pip install pillow   (or: conda install pillow)")
    if not Path(args.names).exists():
        sys.exit(f"ERROR: {args.names} not found - run fetch_taxon_names.py first")

    with open(args.names, encoding="utf-8-sig", newline="") as f:
        names = {nfc(r["taxon"]): r for r in csv.DictReader(f, delimiter=DELIM) if r.get("taxon")}
    rows = read_csv(args.photos)
    for t, n in names.items():
        if t not in rows:
            rows[t] = {c: "" for c in COLS}
            rows[t].update(taxon=t, scientific_name=n.get("scientific_name") or t.replace("_", " "))

    rejects = read_rejects()
    if args.review:
        write_review(REVIEW_FILE, rows, names, rejects)
        print(f"Wrote {REVIEW_FILE.name}. Open it in the browser, click the bad photos, copy the command.")
        return

    # --reject / --block / --unblock: by scientific name (or the taxon key), any upper/lower case
    by_name = {}
    for r in rows.values():
        by_name.setdefault(r["scientific_name"].lower(), r); by_name.setdefault(r["taxon"].lower(), r)
    redo, notes, done = set(), [], Counter()
    for flag, wanted in (("reject", args.reject), ("block", args.block), ("unblock", args.unblock)):
        for w in wanted:
            r = by_name.get(nfc(w).strip().lower())
            if not r:
                notes.append(f"--{flag} {w}: not in the species list (check the spelling)")
                continue
            if r["status"] == "manual":
                notes.append(f"--{flag} {w}: this is your own photo - replace or delete it in photos_manual/")
                continue
            done[flag] += 1
            if flag == "reject":
                if r["source_url"] and r["source_url"] not in rejects.get(r["scientific_name"].lower(), set()):
                    add_reject(r["scientific_name"], r["source_url"])
                    rejects.setdefault(r["scientific_name"].lower(), set()).add(r["source_url"])
                r.update(file="", status="", photographer="", license="", license_url="", source="", source_url="", note="")
                redo.add(r["taxon"])
            elif flag == "block":
                r.update(file="", status="blocked", photographer="", license="", license_url="", source="", source_url="", note="")
            elif r["status"] == "blocked":
                r["status"] = ""
    if args.reject or args.block or args.unblock:
        print(f"Rejected {done['reject']}, blocked {done['block']}, unblocked {done['unblock']}" + ("" if not notes else ":"))
        for n in notes:
            print("   ", n)

    # your own photos first
    manual = {}
    if MANUAL_DIR.exists():
        for p in MANUAL_DIR.iterdir():
            if p.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff"):
                manual[p.stem.replace("_", " ").strip().lower()] = p
    counts, problems = Counter(), []
    for r in rows.values():
        p = manual.get(r["scientific_name"].lower())
        if p:
            dest = IMG_DIR / f"{slug(r['scientific_name'])}.jpg"
            if r["status"] != "manual" or not dest.exists() or dest.stat().st_mtime < p.stat().st_mtime:
                err = make_thumb(p.read_bytes(), dest)
                if err:
                    problems.append(f"{p.name}: {err}")
                    continue
                if r["status"] != "manual":               # replacing a downloaded photo: its credit no longer applies
                    r.update(photographer="", license="", license_url="", source="own photo", source_url="", note="")
                r.update(file=f"img/species/{dest.name}", status="manual", source=r["source"] or "own photo",
                         checked=date.today().isoformat())
                counts["manual"] += 1
            if not r["photographer"] or not r["license"]:
                problems.append(f"{p.name}: fill in photographer and license for {r['scientific_name']} in {args.photos}")

    def needs(r):
        if r["status"] in KEEP:
            return False
        if r["taxon"] in redo or args.recheck or r["status"] in ("", "error"):
            return True
        return args.retry and r["status"] == "none"

    todo = [r for r in rows.values() if needs(r)]
    if args.limit:
        todo = todo[: args.limit]
    print(f"Looking for photos of {len(todo)} taxa ...")
    for i, r in enumerate(todo, 1):
        name, errs, got, m = r["scientific_name"], [], None, None
        turned_down = rejects.get(name.lower(), set())
        alts = [a.strip() for a in name.split(" / ") if a.strip()]   # LCA hit: several possible species
        for alt in alts:
            m, err = gbif_match(http, alt)
            if err:
                errs.append(f"GBIF: {err}")
            observed = []                                         # photos from observations near us
            if m:
                observed.append(("gbif_no", gbif_photo(http, m, "NO")))
                if not args.no_sweden:
                    observed.append(("gbif_se", gbif_photo(http, m, "SE")))
            picked = []                                           # photos chosen by people: Commons, iNaturalist
            if not args.no_commons:
                picked.append(("commons", commons_photo(http, alt)))
            if not args.no_inat:
                picked.append(("inat", inat_photo(http, alt)))
            # a photo was turned down: try the hand-picked photos first
            sources = picked + observed if r["taxon"] in redo else observed + picked
            if m and not args.no_world:
                sources.append(("gbif_world", gbif_photo(http, m, None)))
            got = first_photo(http, sources, turned_down, IMG_DIR / f"{slug(name)}.jpg", errs)
            if got:
                got += (alt,)
                break
        r["checked"] = date.today().isoformat()
        if got:
            status, c, dest, alt = got
            note = ""
            if len(alts) > 1:
                note = f"photo of {alt}, one of {len(alts)} possible species"
            elif m and m.get("rank") not in ("species", "subspecies", "variety", "form", "") and c.get("species") \
                    and c["species"].lower() != name.lower():
                note = f"photo of {c['species']} (a species in this {m['rank']})"
            r.update(file=f"img/species/{dest.name}", photographer=c["photographer"], license=c["license"],
                     license_url=c["license_url"], source=c["source"], source_url=c["source_url"], note=note, status=status)
        else:
            r.update(file="", status="error" if errs else "none")
            problems += [f"{name}: {e}" for e in errs]
        counts[r["status"]] += 1
        if i % 25 == 0:
            print(f"   {i} / {len(todo)}")
            write_csv(args.photos, rows)                      # keep what we have if the run is stopped

    # remove thumbnails that no row points to any more
    used = {Path(r["file"]).name for r in rows.values() if r["file"]}
    if IMG_DIR.exists():
        for p in IMG_DIR.glob("*.jpg"):
            if p.name not in used:
                p.unlink()
    write_csv(args.photos, rows)
    write_credits(kc.DOCS_DIR / "photo_credits.html", rows, names)
    write_review(REVIEW_FILE, rows, names, rejects)
    st = Counter(r["status"] or "not asked" for r in rows.values())
    size = sum(p.stat().st_size for p in IMG_DIR.glob("*.jpg")) if IMG_DIR.exists() else 0
    print("\n================== SPECIES PHOTOS ==================")
    print(f"This run: " + (", ".join(f"{k} {v}" for k, v in counts.most_common()) or "nothing to look up"))
    print("All taxa: " + ", ".join(f"{k} {v}" for k, v in st.most_common()))
    print(f"Photos: {len(used)} files, {size / 1024:.0f} KB in docs/img/species/   Credits: docs/photo_credits.html")
    if http.dead:
        print("Refused by: " + "; ".join(f"{h} ({w})" for h, w in http.dead.items()))
    if problems:
        print("Problems:")
        for p in list(dict.fromkeys(problems))[:15]:
            print("   ", p)
    if redo:
        print("Replaced: " + ", ".join(f"{rows[t]['scientific_name']} ({rows[t]['status'] or 'none'})" for t in sorted(redo)))
    print(f"Check the photos: open {REVIEW_FILE.name} in the browser, click the bad ones, copy the command.")
    print("====================================================")


if __name__ == "__main__":
    main()
