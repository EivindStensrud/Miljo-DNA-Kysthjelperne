#!/usr/bin/env python3
"""
fetch_taxon_names.py  -  look up Norwegian and English common names for the species in your eDNA data and keep
                         them in an editable CSV: docs/taxon_names.csv

USAGE
    (MAIN script: lives in the home directory and serves all projects. See LAYOUT.txt.)

    python fetch_taxon_names.py                          # docs/edna_species_long.csv -> docs/taxon_names.csv
    python fetch_taxon_names.py --nortaxa nortaxa.zip    # use a Nortaxa file you downloaded yourself (see SOURCES)
    python fetch_taxon_names.py --offline                # only add new taxa to the CSV (no internet needed)
    python fetch_taxon_names.py --recheck                # ask again for everything except your manual names
    python fetch_taxon_names.py --no-worms               # do not use WoRMS as the last source
    python fetch_taxon_names.py --debug-dir debug        # save the raw answers (to see what a service returned)
    python fetch_taxon_names.py --test-sources           # only check which sources can be reached, change nothing

SOURCES  (tried in this order for every taxon that has no name yet)
    1. Nortaxa  - Artsdatabanken's register of names, as one download (Darwin Core Archive, ~8 MB, updated weekly,
                  CC BY 4.0):  https://ipt.artsdatabanken.no/resource?r=artsnavnebase
                  The script downloads it to cache/nortaxa.zip (re-used for 7 days). If the download is refused,
                  open that page in a browser, click "Data as a DwC-A file", and run with --nortaxa <the zip>.
                  No per-species questions to a web service, so it cannot be blocked half-way.
    2. Artsdatabanken Taxon API  - https://artsdatabanken.no/Api/Taxon/ScientificName?ScientificName=<name>, then
                  /Api/Taxon/<id>. Only asked when Nortaxa has no answer, or to pick the preferred name when Nortaxa
                  lists several Norwegian names without saying which one is preferred.
    3. WoRMS     - World Register of Marine Species, Norwegian vernacular names (AphiaVernacularsByAphiaID).
                  Often fills marine species that Artsdatabanken has no Norwegian name for. Status 'worms'.
    English names: 1 Nortaxa / Artsdatabanken (if they have one), 2 WoRMS, 3 GBIF (the most used English name there).
    Names are free to use (Artsdatabanken, WoRMS, GBIF: CC BY 4.0 or more open). Credit them on the website.

HOW THE CSV WORKS  (open it in Excel / a text editor; separator is ;)
    taxon            name as it appears in the species table (Gadus_morhua, or 2025: "Abra alba")
    scientific_name  the same with a space (Gadus morhua)
    norwegian_name   bokmål name that the website shows
    norwegian_name_nn  nynorsk name if it differs
    status           artsdatabanken   found in Nortaxa / the Artsdatabanken Taxon API
                     worms            found in WoRMS (no name in Artsdatabanken)
                     manual           YOU typed the name - never overwritten by this script
                     unverified       a starting suggestion that has not been checked yet
                     ambiguous        LCA name with several species (A_B_C): not looked up. You may still type a name,
                                      e.g. a common name that fits all of them (then it becomes 'manual')
                     no_norwegian_name  the taxon is known but no source has a Norwegian name for it
                     not_found        no source knows this name
                     error            network problem, tried again automatically next time
    source / taxon_id / accepted_name / checked   information about the lookup
    english_name     English common name (shown when the website is in English; Norwegian name if this is empty)
    english_source   where it came from: Nortaxa / Artsdatabanken / WoRMS / GBIF, 'manual' (YOU typed it - never
                     overwritten), 'none' (no source has one; asked again with --retry), 'error' (asked again next run)

    To add a missing name: type it in norwegian_name (or english_name). Leave status / english_source empty or "manual".
    The file lives in docs/ (next to index.html). The website shows "Torsk (Gadus morhua)".
"""
import argparse
import csv
import io
import json
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

import kyst_common as kc

DELIM = ";"
COLS = ["taxon", "scientific_name", "norwegian_name", "norwegian_name_nn", "status", "source", "taxon_id",
        "accepted_name", "checked", "english_name", "english_source"]
ADB_API = "https://artsdatabanken.no"
WORMS_API = "https://www.marinespecies.org/rest"
GBIF_API = "https://api.gbif.org/v1"
NORTAXA_URL = "https://ipt.artsdatabanken.no/archive.do?r=artsnavnebase"
NORTAXA_MAX_AGE_DAYS = 7
SKIP_TAXA = {"no identification", "no_identification", ""}
HEADERS = {"Accept": "application/json, */*;q=0.5",
           "User-Agent": "Mozilla/5.0 (compatible; kysthjelperne-dashboard/1.1; University of Oslo citizen science; "
                         "+https://folkeforskning.uiocloud.no)"}
SRC_NORTAXA = "Nortaxa (Artsdatabanken)"
SRC_ADB = "Artsdatabanken Taxon API"
SRC_WORMS = "WoRMS"
SRC_GBIF = "GBIF"


def nfc(s):
    return unicodedata.normalize("NFC", s or "")


ALT = re.compile(r"_(?=[^\d_])")


def alternatives(taxon):
    """2022 style 'Gadus_morhua' ('_' = space) -> 1 name.  LCA style 'Acartia hudsonica_Acartia tonsa' (names have
    spaces, '_' separates species that the marker cannot tell apart) -> 2 names.  '_13B' inside a strain name stays."""
    return ALT.split(taxon) if " " in taxon else [taxon.replace("_", " ")]


def sci(taxon):
    return " / ".join(re.sub(r"\s+", " ", a).strip() for a in alternatives(taxon))


def key(name):
    """Comparable form of a scientific name: lower case, single spaces."""
    return re.sub(r"\s+", " ", nfc(name)).strip().lower()


def lang_kind(code):
    """'nb' (bokmål), 'nn' (nynorsk), 'unknown' (not stated) or 'other' (Sami, English, ...)."""
    c = str(code or "").lower().replace("_", "-").strip()
    if not c:
        return "unknown"
    if c.startswith(("nb", "nob", "no-bok", "bokm", "norwegian bokm")) or c in ("no", "nor", "no-no", "norwegian"):
        return "nb"
    if c.startswith(("nn", "nno", "nynorsk", "norwegian nyn")):
        return "nn"
    if c.startswith(("en", "eng")):
        return "en"
    return "other"


def choose_en(names):
    """English name from [(name, kind, preferred)]: a preferred one, else the most frequent one (case ignored)."""
    c = [n for n in names if n[1] == "en" and n[0]]
    pref = [n for n in c if n[2]]
    if pref:
        return pref[0][0]
    if not c:
        return ""
    counts = Counter(n[0].strip().lower() for n in c)
    top = counts.most_common(1)[0][0]
    return next(n[0].strip() for n in c if n[0].strip().lower() == top)


def choose(names):
    """names: [(name, lang_kind, preferred True/False/None)] -> (bokmål, nynorsk, unsure)
    unsure = several bokmål names and nothing says which one is preferred."""
    def best(kind):
        c = [n for n in names if n[1] == kind and n[0]]
        pref = [n for n in c if n[2]]
        if pref:
            return pref[0][0], False
        uniq = list(dict.fromkeys(n[0] for n in c))
        return (uniq[0] if uniq else ""), len(uniq) > 1
    nb, unsure = best("nb")
    if not nb:
        nb, unsure = best("unknown")
    nn, _ = best("nn")
    if not nb and nn:
        nb, nn = nn, ""
    return nb, (nn if nn.lower() != nb.lower() else ""), unsure


# ----------------------------------------------------------------------------------------------
# network
# ----------------------------------------------------------------------------------------------
class Http:
    def __init__(self, debug_dir=None, delay=0.3):
        self.debug_dir = Path(debug_dir) if debug_dir else None
        self.delay = delay
        self.dead = {}                                    # host -> reason, once a host refuses us we stop asking
        self.memo = {}                                    # url -> answer (WoRMS is asked for both languages)

    def get(self, url, binary=False, attempts=3, timeout=30):
        """-> (data, error). 404 / 204 -> ([], None)."""
        if url in self.memo:
            return self.memo[url], None
        host = urllib.parse.urlparse(url).netloc
        if host in self.dead:
            return None, self.dead[host]
        last = None
        for i in range(attempts):
            try:
                with urllib.request.urlopen(urllib.request.Request(url, headers=HEADERS), timeout=timeout) as r:
                    raw = r.read()
                    if self.delay:
                        time.sleep(self.delay)
                    if binary:
                        return raw, None
                    if r.status == 204 or not raw.strip():
                        return [], None
                    data = json.loads(raw.decode("utf-8"))
                    self._save(url, data)
                    self.memo[url] = data
                    return data, None
            except urllib.error.HTTPError as e:
                if e.code in (404, 204):
                    self.memo[url] = []
                    return [], None
                last = f"HTTP {e.code}"
                if e.code in (401, 403):                      # refused: asking again will not help
                    self.dead[host] = f"{last} (the service refuses this computer)"
                    return None, self.dead[host]
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as e:
                last = str(getattr(e, "reason", e))
            time.sleep(1.5 * (i + 1))
        return None, last

    def _save(self, url, data):
        if self.debug_dir:
            self.debug_dir.mkdir(parents=True, exist_ok=True)
            name = re.sub(r"\W+", "_", url.split("//", 1)[-1])[:150] + ".json"
            (self.debug_dir / name).write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


# ----------------------------------------------------------------------------------------------
# source 1: Nortaxa Darwin Core Archive
# ----------------------------------------------------------------------------------------------
DWC = "http://rs.tdwg.org/dwc/terms/"
GBIF = "http://rs.gbif.org/terms/1.0/"


def _read_table(zf, node, ns):
    """One <core> or <extension> of meta.xml -> (rows as dicts keyed by term name, id column name)."""
    loc = node.find(f"{ns}files/{ns}location").text.strip()
    delim = (node.get("fieldsTerminatedBy") or "\\t").encode().decode("unicode_escape")
    quote = (node.get("fieldsEnclosedBy") or "").encode().decode("unicode_escape")
    skip = int(node.get("ignoreHeaderLines") or 0)
    enc = node.get("encoding") or "UTF-8"
    cols = {}
    for f in node.findall(f"{ns}field"):
        if f.get("index") is not None:
            cols[int(f.get("index"))] = f.get("term").rstrip("/").rsplit("/", 1)[-1]
    idn = node.find(f"{ns}id") if node.find(f"{ns}id") is not None else node.find(f"{ns}coreid")
    if idn is not None:
        cols.setdefault(int(idn.get("index")), "_id")
        id_col = cols[int(idn.get("index"))]
    else:
        id_col = None
    text = io.TextIOWrapper(zf.open(loc), encoding=enc, newline="")
    reader = csv.reader(text, delimiter=delim, quotechar=quote or '"', quoting=csv.QUOTE_MINIMAL if quote else csv.QUOTE_NONE)
    rows = []
    for i, r in enumerate(reader):
        if i < skip:
            continue
        rows.append({name: (r[ix].strip() if ix < len(r) else "") for ix, name in cols.items()})
    return rows, id_col


def canonical(name):
    """'Gadus morhua Linnaeus, 1758' -> 'Gadus morhua'; 'Calanus finmarchicus (Gunnerus, 1770)' -> 'Calanus
    finmarchicus'. Keeps the genus and the lower-case words after it (epithets, 'subsp.', 'var.')."""
    words = nfc(name).split()
    out = words[:1]
    for w in words[1:]:
        if not w[:1].islower():
            break
        out.append(w)
    return " ".join(out)


class Nortaxa:
    """Scientific name -> Norwegian names, from the Nortaxa Darwin Core Archive."""

    def __init__(self, path):
        with zipfile.ZipFile(path) as zf:
            meta = ET.fromstring(zf.read("meta.xml"))
            ns = meta.tag.split("}")[0] + "}" if meta.tag.startswith("{") else ""
            core, core_id = _read_table(zf, meta.find(f"{ns}core"), ns)
            vern = []
            for ext in meta.findall(f"{ns}extension"):
                if "vernacular" in (ext.get("rowType") or "").lower():
                    vern, vern_id = _read_table(zf, ext, ns)
        if not core:
            raise ValueError("the archive has no taxa")
        self.by_id = {}
        self.by_name = defaultdict(list)
        for r in core:
            tid = r.get(core_id) or r.get("taxonID") or ""
            self.by_id[tid] = r
            name = r.get("scientificName", "")
            auth = r.get("scientificNameAuthorship", "")
            if auth and name.endswith(auth):                  # "Gadus morhua Linnaeus, 1758" -> "Gadus morhua"
                name = name[: -len(auth)]
            for k in {key(name), key(canonical(name)), key(r.get("canonicalName", ""))} - {""}:
                self.by_name[k].append(tid)
        self.names = defaultdict(list)                        # taxon id -> [(name, kind, preferred)]
        for r in vern:
            pref = str(r.get("isPreferredName", "") or r.get("nomenclaturalStatus", "") or r.get("taxonRemarks", "")).lower()
            preferred = True if pref in ("true", "1", "yes", "preferred", "ja") else (False if pref in ("false", "0", "no") else None)
            self.names[r.get(vern_id, "")].append((r.get("vernacularName", ""), lang_kind(r.get("language")), preferred))
        self.n_taxa, self.n_names = len(core), len(vern)

    def lookup(self, query):
        """-> None (unknown name) or dict(nb, nn, unsure, taxon_id, accepted)."""
        ids = self.by_name.get(key(query), [])
        if not ids:
            return None
        best = None
        for tid in ids:
            r = self.by_id.get(tid, {})
            status = r.get("taxonomicStatus", "").lower()
            acc_id = r.get("acceptedNameUsageID", "")
            use = acc_id if acc_id and acc_id != tid and acc_id in self.by_id else tid
            names = self.names.get(use, []) + (self.names.get(tid, []) if use != tid else [])
            nb, nn, unsure = choose(names)
            acc = self.by_id[use].get("scientificName", "") if use != tid else ""
            cand = dict(nb=nb, nn=nn, unsure=unsure, en=choose_en(names), taxon_id=r.get("taxonID", "") or use, accepted=acc,
                        rank=(0 if status in ("", "accepted", "valid") else 1, 0 if nb else 1))
            if best is None or cand["rank"] < best["rank"]:
                best = cand
        return best


def get_nortaxa(args, http):
    if args.no_nortaxa:
        return None, "switched off"
    path = Path(args.nortaxa) if args.nortaxa else kc.HOME_DIR / "cache" / "nortaxa.zip"
    fresh = path.exists() and (time.time() - path.stat().st_mtime) < NORTAXA_MAX_AGE_DAYS * 86400
    if not args.nortaxa and not fresh and not args.offline:
        print("Downloading Nortaxa (Artsdatabanken's register of names, ~8 MB) ...")
        data, err = http.get(NORTAXA_URL, binary=True, timeout=180)
        if data and data[:2] == b"PK":
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        elif not path.exists():
            return None, (err or "the answer was not a zip file") + \
                " - download it in a browser from https://ipt.artsdatabanken.no/resource?r=artsnavnebase " \
                "(\"Data as a DwC-A file\") and run again with --nortaxa <the zip file>"
    if not path.exists():
        return None, f"{path} not found"
    try:
        nt = Nortaxa(path)
    except (zipfile.BadZipFile, KeyError, ValueError, ET.ParseError, AttributeError) as e:
        return None, f"could not read {path}: {e}"
    print(f"Nortaxa: {nt.n_taxa} taxa, {nt.n_names} vernacular names ({path}, {date.fromtimestamp(path.stat().st_mtime)})")
    return nt, None


# ----------------------------------------------------------------------------------------------
# source 2: Artsdatabanken Taxon API
# ----------------------------------------------------------------------------------------------
def adb_names(taxon):
    """Names from an /Api/Taxon/<id> answer.  Fields seen: vernacularNames [{vernacularName, language 'nb-NO',
    nomenclaturalStatus 'preferred'}], PreferredVernacularName {...}."""
    names = []
    for v in (taxon.get("vernacularNames") or taxon.get("VernacularNames") or []):
        if isinstance(v, dict):
            st = str(v.get("nomenclaturalStatus") or v.get("isPreferredName") or "").lower()
            names.append((str(v.get("vernacularName") or v.get("Name") or "").strip(),
                          lang_kind(v.get("language") or v.get("languageIsoCode")), st in ("preferred", "true", "1")))
    pref = taxon.get("PreferredVernacularName") or taxon.get("preferredVernacularName")
    if isinstance(pref, dict) and pref.get("vernacularName"):
        names.insert(0, (pref["vernacularName"].strip(), lang_kind(pref.get("language")) if pref.get("language") else "nb", True))
    return names


def adb_lookup(http, name):
    """-> (result dict or None, error)."""
    data, err = http.get(f"{ADB_API}/Api/Taxon/ScientificName?" + urllib.parse.urlencode({"ScientificName": name}))
    if err:
        return None, err
    data = data if isinstance(data, list) else [data]
    hits = [d for d in data if isinstance(d, dict) and key(d.get("scientificName", "")) == key(name)] or \
           [d for d in data if isinstance(d, dict)]
    if not hits:
        return None, None
    h = sorted(hits, key=lambda d: str(d.get("taxonomicStatus", "")).lower() not in ("valid", "accepted"))[0]
    tid = h.get("taxonID")
    if not tid:
        return None, None
    taxon, err = http.get(f"{ADB_API}/Api/Taxon/{tid}")
    if err:
        return None, err
    if not isinstance(taxon, dict):
        return None, None
    names = adb_names(taxon)
    nb, nn, unsure = choose(names)
    acc = taxon.get("AcceptedName") or {}
    acc_name = acc.get("scientificName", "") if isinstance(acc, dict) else ""
    return dict(nb=nb, nn=nn, unsure=unsure, en=choose_en(names), taxon_id=str(tid),
                accepted=acc_name if key(acc_name) != key(name) else ""), None


# ----------------------------------------------------------------------------------------------
# source 3: WoRMS
# ----------------------------------------------------------------------------------------------
def worms_lookup(http, name):
    aid, err = http.get(f"{WORMS_API}/AphiaIDByName/{urllib.parse.quote(name)}?marine_only=false")
    if err:
        return None, err
    if not isinstance(aid, int) or aid <= 0:                  # -999 = several matches, [] = none
        return None, None
    rec, err = http.get(f"{WORMS_API}/AphiaRecordByAphiaID/{aid}")
    valid = rec.get("valid_AphiaID") if isinstance(rec, dict) and rec.get("valid_AphiaID") else aid
    vern, err = http.get(f"{WORMS_API}/AphiaVernacularsByAphiaID/{valid}")
    if err:
        return None, err
    names = [(str(v.get("vernacular", "")).strip(), lang_kind(v.get("language_code")), None)
             for v in (vern or []) if isinstance(v, dict)]
    nb, nn, unsure = choose(names)
    acc = rec.get("valid_name", "") if isinstance(rec, dict) else ""
    return dict(nb=nb, nn=nn, unsure=unsure, en=choose_en(names), taxon_id=f"AphiaID:{valid}",
                accepted=acc if acc and key(acc) != key(name) else ""), None


# ----------------------------------------------------------------------------------------------
# GBIF (English names only)
# ----------------------------------------------------------------------------------------------
def gbif_english(http, name):
    m, err = http.get(f"{GBIF_API}/species/match?" + urllib.parse.urlencode({"name": name, "strict": "true"}))
    if err:
        return None, err
    if not isinstance(m, dict) or m.get("matchType") not in ("EXACT",) or not m.get("usageKey"):
        return "", None
    k = m.get("acceptedUsageKey") or m["usageKey"]
    v, err = http.get(f"{GBIF_API}/species/{k}/vernacularNames?limit=300")
    if err:
        return None, err
    res = (v or {}).get("results", []) if isinstance(v, dict) else []
    return choose_en([(str(x.get("vernacularName", "")), lang_kind(x.get("language")), bool(x.get("preferred")))
                      for x in res if isinstance(x, dict)]), None


# ----------------------------------------------------------------------------------------------
# CSV
# ----------------------------------------------------------------------------------------------
def read_names(path):
    rows = {}
    if Path(path).exists():
        with open(path, encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f, delimiter=DELIM):
                if r.get("taxon"):
                    rows[nfc(r["taxon"])] = {c: nfc(r.get(c, "")) for c in COLS}
    return rows


def write_names(path, rows):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COLS, delimiter=DELIM)
        w.writeheader()
        for k in sorted(rows, key=str.lower):
            w.writerow(rows[k])


def taxa_in(species_path):
    taxa = set()
    with open(species_path, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f, delimiter=DELIM):
            t = nfc(r.get("taxon", "")).strip()
            if t.lower() not in SKIP_TAXA:
                taxa.add(t)
    return taxa


def test_sources(args, http):
    print("Checking the sources with 'Gadus morhua' (torsk) ...")
    nt, err = get_nortaxa(args, http)
    print("  1 Nortaxa:      ", (nt.lookup("Gadus morhua") or {}).get("nb", "no name") if nt else f"NOT AVAILABLE - {err}")
    r, err = adb_lookup(http, "Gadus morhua")
    print("  2 Taxon API:    ", (r or {}).get("nb", "no name") if not err else f"NOT AVAILABLE - {err}")
    r, err = worms_lookup(http, "Gadus morhua")
    print("  3 WoRMS:        ", f"{(r or {}).get('nb') or 'no name'} / {(r or {}).get('en') or 'no English name'}" if not err else f"NOT AVAILABLE - {err}")
    en, err = gbif_english(http, "Gadus morhua")
    print("  GBIF (English): ", (en or "no name") if not err else f"NOT AVAILABLE - {err}")


def main():
    ap = argparse.ArgumentParser(description="Norwegian names for eDNA taxa (Nortaxa / Artsdatabanken / WoRMS).")
    ap.add_argument("--species", default=str(kc.DOCS_DIR / "edna_species_long.csv"))
    ap.add_argument("--names", default=str(kc.DOCS_DIR / "taxon_names.csv"))
    ap.add_argument("--nortaxa", help="a Nortaxa DwC-A zip you downloaded yourself")
    ap.add_argument("--no-nortaxa", action="store_true", help="do not use the Nortaxa download")
    ap.add_argument("--no-api", action="store_true", help="do not ask the Artsdatabanken Taxon API")
    ap.add_argument("--no-worms", action="store_true", help="do not ask WoRMS")
    ap.add_argument("--no-gbif", action="store_true", help="do not ask GBIF (English names)")
    ap.add_argument("--no-english", action="store_true", help="do not look up English names")
    ap.add_argument("--delay", type=float, default=0.3, help="seconds between web requests (be polite)")
    ap.add_argument("--offline", action="store_true", help="only add new taxa (and use a Nortaxa file already here)")
    ap.add_argument("--retry", action="store_true", help="also ask again for not_found / no_norwegian_name rows")
    ap.add_argument("--recheck", action="store_true", help="ask again for everything except manual names")
    ap.add_argument("--debug-dir", help="save raw web answers here")
    ap.add_argument("--test-sources", action="store_true", help="only check which sources work")
    args = ap.parse_args()
    http = Http(args.debug_dir, args.delay)
    if args.test_sources:
        return test_sources(args, http)

    if not Path(args.species).exists():
        sys.exit(f"ERROR: {args.species} not found (build it first with build_edna_dataset.py)")
    rows = read_names(args.names)
    new = 0
    for t in sorted(taxa_in(args.species)):
        if t not in rows:
            rows[t] = {c: "" for c in COLS}
            rows[t].update(taxon=t, scientific_name=sci(t))
            new += 1
    for r in rows.values():                                  # a name typed by hand is a manual name
        r["scientific_name"] = r["scientific_name"] or sci(r["taxon"])
        if r["norwegian_name"] and r["status"] in ("", "manual"):
            r["status"] = "manual"
            r["source"] = r["source"] or "manual"
        if r["english_name"] and r["english_source"] in ("", "manual"):
            r["english_source"] = "manual"
        if len(alternatives(r["taxon"])) > 1 and not r["norwegian_name"]:
            r["status"], r["source"] = "ambiguous", "LCA: several species share this sequence"

    def needs_lookup(r):
        if r["status"] in ("manual", "ambiguous"):
            return False
        if args.recheck or r["status"] in ("", "unverified", "error"):
            return True
        return args.retry and r["status"] in ("not_found", "no_norwegian_name")

    todo = [r for r in rows.values() if needs_lookup(r)]
    counts, problems = Counter(), []
    nt, nt_err = (None, "offline") if (args.offline and not args.nortaxa and not (kc.HOME_DIR / "cache" / "nortaxa.zip").exists()) \
        else get_nortaxa(args, http)
    if nt_err:
        problems.append(f"Nortaxa: {nt_err}")
    print(f"Looking up {len(todo)} taxa ({new} new) ...")

    nt_cache = {}                                             # scientific name -> Nortaxa answer (for English pass)
    for i, r in enumerate(todo, 1):
        name, today = r["scientific_name"], date.today().isoformat()
        found, res, src, errs = False, None, "", []
        if nt:
            res = nt.lookup(name)
            nt_cache[name] = res
            if res is not None:
                found, src = True, SRC_NORTAXA
        web_ok = not args.offline
        if web_ok and not args.no_api and (res is None or not res["nb"] or res["unsure"]):
            api, err = adb_lookup(http, name)
            if err:
                errs.append(f"Artsdatabanken: {err}")
            elif api is not None:
                found = True
                if api["nb"] or res is None:
                    res, src = api, SRC_ADB
        if web_ok and not args.no_worms and (res is None or not res["nb"]):
            w, err = worms_lookup(http, name)
            if err:
                errs.append(f"WoRMS: {err}")
            elif w is not None:
                found = True
                if w["nb"]:
                    res, src = w, SRC_WORMS
                elif res is None:
                    res = w
        r["checked"] = today
        if res and res["nb"]:
            note = " (several names, first one taken - check)" if res["unsure"] else ""
            r.update(norwegian_name=res["nb"], norwegian_name_nn=res["nn"], source=src + note,
                     status="worms" if src == SRC_WORMS else "artsdatabanken",
                     taxon_id=res["taxon_id"], accepted_name=res["accepted"])
            counts[r["status"]] += 1
        elif r["status"] == "unverified":                     # keep a starting suggestion, it is still flagged
            counts["unverified"] += 1
        elif found:
            r.update(status="no_norwegian_name", source="known, but no Norwegian name in " + ", ".join(
                         s for s, on in ((SRC_NORTAXA, nt), (SRC_ADB, web_ok and not args.no_api), (SRC_WORMS, web_ok and not args.no_worms)) if on),
                     taxon_id=(res or {}).get("taxon_id", ""), accepted_name=(res or {}).get("accepted", ""))
            counts["no_norwegian_name"] += 1
        elif errs:                                            # a source could not be asked: try again next run
            r["status"] = "error"
            counts["error"] += 1
            problems += [f"{name}: {e}" for e in errs]
        else:
            r["status"] = "not_found"
            counts["not_found"] += 1
        if i % 50 == 0:
            print(f"   {i} / {len(todo)}")

    # ---- English names ----
    def needs_en(r):
        if args.no_english or r["status"] == "ambiguous" or r["english_source"] == "manual" or len(alternatives(r["taxon"])) > 1:
            return False
        if args.recheck or r["english_source"] in ("", "error"):
            return True
        return args.retry and r["english_source"] == "none"

    todo_en = [r for r in rows.values() if needs_en(r)]
    en_counts = Counter()
    if todo_en:
        print(f"Looking up English names for {len(todo_en)} taxa ...")
    for i, r in enumerate(todo_en, 1):
        name, en, src, errs = r["scientific_name"], "", "", []
        res = nt_cache[name] if name in nt_cache else (nt.lookup(name) if nt else None)
        if res and res.get("en"):
            en, src = res["en"], SRC_NORTAXA
        if not en and not args.offline and not args.no_worms:
            w, err = worms_lookup(http, name)
            if err:
                errs.append(f"WoRMS: {err}")
            elif w and w.get("en"):
                en, src = w["en"], SRC_WORMS
        if not en and not args.offline and not args.no_gbif:
            g, err = gbif_english(http, name)
            if err:
                errs.append(f"GBIF: {err}")
            elif g:
                en, src = g, SRC_GBIF
        if en:
            r["english_name"], r["english_source"] = en[:1].upper() + en[1:], src
        elif args.offline:
            continue
        else:
            r["english_name"], r["english_source"] = "", ("error" if errs else "none")
            problems += [f"{name} (English): {e}" for e in errs]
        en_counts[r["english_source"]] += 1
        if i % 50 == 0:
            print(f"   {i} / {len(todo_en)}")

    write_names(args.names, rows)
    st = Counter(r["status"] or "empty" for r in rows.values())
    print("\n================== TAXON NAMES ==================")
    print(f"File: {args.names}   ({len(rows)} taxa, {new} added this run)")
    print("This run: " + (", ".join(f"{k} {v}" for k, v in counts.most_common()) or "nothing to look up"))
    for k, v in st.most_common():
        print(f"   {v:4d}  {k}")
    if not args.no_english:
        est = Counter(r["english_source"] or "not asked" for r in rows.values() if r["status"] != "ambiguous")
        print("English names: " + ", ".join(f"{k} {v}" for k, v in est.most_common()))
    missing = sorted(r["scientific_name"] for r in rows.values() if not r["norwegian_name"] and r["status"] != "ambiguous")
    if missing:
        print(f"\nWithout a Norwegian name ({len(missing)}): " + ", ".join(missing[:40]) + (" ..." if len(missing) > 40 else ""))
        print("Type the name in the 'norwegian_name' column (status stays empty or 'manual') - it is kept on re-runs.")
    renamed = sorted((r["scientific_name"], canonical(r["accepted_name"])) for r in rows.values()
                     if r["accepted_name"] and key(canonical(r["accepted_name"])) != key(r["scientific_name"]))
    if renamed:
        print(f"\nNames in your data that the registers call by another (accepted) name ({len(renamed)}):")
        for a, b in renamed[:40]:
            print(f"   {a}  ->  {b}")
        if len(renamed) > 40:
            print(f"   ... and {len(renamed) - 40} more (column accepted_name)")
        print("   The names and the alien-species check use the accepted name; the data keeps the NCBI name.")
    unsure = [r["scientific_name"] for r in rows.values() if "several names" in r["source"]]
    if unsure:
        print(f"\nSeveral Norwegian names, first one taken - please check ({len(unsure)}): " + ", ".join(sorted(unsure)[:20]))
    if http.dead:
        print("\nRefused by: " + "; ".join(f"{h} ({why})" for h, why in http.dead.items()))
    if problems:
        print("\nProblems:")
        for p in list(dict.fromkeys(problems))[:15]:
            print("   ", p)
    print("=================================================")


if __name__ == "__main__":
    main()
