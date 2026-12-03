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

SOURCES  (in this order; only openly licensed photos: CC0, public domain, CC BY, CC BY-SA)
    0. YOUR OWN photos: put the file in  photos_manual/  named after the species, e.g.
       photos_manual/Gadus morhua.jpg   (jpg/png/webp, any size). Then fill in photographer and licence for that
       species in docs/taxon_photos.csv (columns photographer, license). Your photos always win.
    1. Photos from Norwegian observations (Artsobservasjoner, iNaturalist ...) via GBIF   status gbif_no
    2. Photos from Swedish observations (Artportalen ...) via GBIF                         status gbif_se
    3. Wikimedia Commons (the photo on the species' Wikidata item)                         status commons
    Nothing found: status none (asked again with --retry). Network problem: status error (asked again next run).

    Taxa above species level (a genus, a family) get a photo of one species in that group; the website says so.
    Mixed LCA hits (several species) get no photo.

OUTPUT
    docs/img/species/<name>.jpg    small square photo (160 x 160 px, about 5-10 KB), shown at 40 x 40 px
    docs/taxon_photos.csv          taxon; file; photographer; license; license_url; source; source_url; note; status; checked
    docs/photo_credits.html        a page that lists every photo with photographer and licence (linked from the site)

    Photos from GBIF/Commons are someone's work: the credit line is required by the licence. Do not remove it.
    A photo that is wrong (wrong species, a blurry photo): set its status to "blocked" in taxon_photos.csv and run
    again with --retry (it is then skipped), or put your own photo in photos_manual/.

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
HEADERS = {"User-Agent": "kysthjelperne-dashboard/1.1 (University of Oslo citizen science; https://folkeforskning.uiocloud.no)",
           "Accept": "application/json, */*;q=0.5"}
THUMB = 160                                                   # pixels (shown at 40 px: sharp on high-resolution screens)
MAX_DOWNLOAD = 25 * 1024 * 1024
IMG_DIR = kc.DOCS_DIR / "img" / "species"
MANUAL_DIR = kc.HOME_DIR / "photos_manual"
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
    """First openly licensed still image from observations in `country`. -> (candidate dict or None, error)."""
    base = {"taxonKey": match["key"], "mediaType": "StillImage", "country": country, "limit": 50}
    errs = []
    for extra in ({"basisOfRecord": "HUMAN_OBSERVATION"}, {}):
        q, err = http.get(f"{GBIF}/occurrence/search?" + urllib.parse.urlencode({**base, **extra}))
        if err:
            errs.append(err)
            continue
        for occ in (q or {}).get("results", []):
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
                       "source": f"GBIF ({'Norway' if country == 'NO' else 'Sweden'}): {occ.get('datasetName') or occ.get('institutionCode') or ''}".strip(": "),
                       "source_url": f"https://www.gbif.org/occurrence/{occ.get('key')}",
                       "species": occ.get("species") or occ.get("scientificName") or ""}, None
    if errs:
        yield None, errs[0]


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


# ---- main --------------------------------------------------------------------------------------------------------
def test_sources(http):
    print("Checking the sources with 'Gadus morhua' ...")
    m, err = gbif_match(http, "Gadus morhua")
    print("  GBIF species match:", m if not err else f"NOT AVAILABLE - {err}")
    if m:
        c, err = next(gbif_photo(http, m, "NO"), (None, "no photo"))
        print("  GBIF photo (Norway):", (c or {}).get("license") and f"{c['license']} by {c['photographer']}" or f"NOT AVAILABLE - {err}")
    c, err = next(commons_photo(http, "Gadus morhua"), (None, "no photo"))
    print("  Wikimedia Commons:  ", (c or {}).get("license") and f"{c['license']} by {c['photographer']}" or f"NOT AVAILABLE - {err}")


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
    ap.add_argument("--delay", type=float, default=0.3)
    ap.add_argument("--limit", type=int, default=0, help="only this many lookups (for a test run)")
    ap.add_argument("--test-sources", action="store_true")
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
        if r["status"] in KEEP or names.get(r["taxon"], {}).get("status") == "ambiguous" or " / " in r["scientific_name"]:
            return False
        if args.recheck or r["status"] in ("", "error"):
            return True
        return args.retry and r["status"] == "none"

    todo = [r for r in rows.values() if needs(r)]
    if args.limit:
        todo = todo[: args.limit]
    print(f"Looking for photos of {len(todo)} taxa ...")
    for i, r in enumerate(todo, 1):
        name, errs, got = r["scientific_name"], [], None
        m, err = gbif_match(http, name)
        if err:
            errs.append(f"GBIF: {err}")
        sources = []
        if m:
            sources.append(("gbif_no", gbif_photo(http, m, "NO")))
            if not args.no_sweden:
                sources.append(("gbif_se", gbif_photo(http, m, "SE")))
        if not args.no_commons:
            sources.append(("commons", commons_photo(http, name)))
        for status, gen in sources:
            for cand, err in gen:
                if err:
                    errs.append(f"{status}: {err}")
                    break
                data, err = http.get(cand["url"], binary=True)
                if err:
                    continue                                  # that file could not be fetched: try the next photo
                dest = IMG_DIR / f"{slug(name)}.jpg"
                if make_thumb(data, dest):
                    continue
                got = (status, cand, dest)
                break
            if got:
                break
        r["checked"] = date.today().isoformat()
        if got:
            status, c, dest = got
            note = ""
            if m and m.get("rank") not in ("species", "subspecies", "variety", "form", "") and c.get("species") \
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
    print("Check the photos! A wrong one: status 'blocked' in taxon_photos.csv, or your own in photos_manual/.")
    print("====================================================")


if __name__ == "__main__":
    main()
