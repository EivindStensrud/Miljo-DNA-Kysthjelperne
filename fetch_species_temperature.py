#!/usr/bin/env python3
"""
fetch_species_temperature.py  -  warm-water / cold-water species, from where each species has been recorded in the sea
                                 -> docs/species_traits.csv

USAGE
    (MAIN script. Run fetch_taxon_names.py first: the species list is taken from docs/taxon_names.csv.)
    python fetch_species_temperature.py                  species without a value yet
    python fetch_species_temperature.py --warm 13 --cold 7   change the limits (°C) and re-classify (no new lookups)
    python fetch_species_temperature.py --retry          also ask again where OBIS had too few records
    python fetch_species_temperature.py --test-sources   check that OBIS / WoRMS can be reached

HOW IT WORKS  (a "species temperature index", as used in climate-change ecology)
    OBIS (Ocean Biodiversity Information System, the sister database of WoRMS) adds the sea surface temperature of the
    place to every marine record it holds (yearly mean, from Bio-Oracle). For each species the script asks OBIS for the
    number of records per temperature (one quick request covering all records; if that fails, a sample of up to
    3 000 records) and takes the MEDIAN temperature: the typical water temperature where the species lives.
        Only species and genera that WoRMS calls marine are classified (a class or family covers too many species,
        and freshwater / land species are only recorded in the sea at its edges, which would make them look "cold").
        median >= --warm (default 13 °C)  -> warm   (mainly southern / warm-water species; in the Oslofjord at its
                                                     northern edge, so a sign of warm water or warming)
        median <= --cold (default  7 °C)  -> cold   (mainly northern / Arctic species)
        in between                        -> temperate
        fewer than --min-records (20)     -> unknown (freshwater and land species, rarely recorded taxa)
    The yearly mean sea temperature in the outer Oslofjord is roughly 9-10 °C, so "temperate" species are at home.
    The name is first checked in WoRMS, so old names (synonyms) are counted together with the accepted name.
    Mixed LCA hits (several species) are not classified. A genus or family gets the value of all its records.
    The limits are a choice, not a standard: say so when you use the groups (the website does).

OUTPUT  docs/species_traits.csv
    taxon; scientific_name; thermal_group; sst_median; sst_p10; sst_p90; n_records; aphia_id; source; checked
    Your own value in thermal_group (warm / cold / temperate) with source "manual" is never overwritten.
"""
import argparse
import csv
import json
import statistics
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from datetime import date
from pathlib import Path

import kyst_common as kc

DELIM = ";"
COLS = ["taxon", "scientific_name", "thermal_group", "sst_median", "sst_p10", "sst_p90", "n_records", "aphia_id",
        "rank", "habitat", "source", "checked"]
CLASSIFY_RANKS = {"species", "subspecies", "variety", "forma", "genus", "subgenus"}
OBIS = "https://api.obis.org/v3"
WORMS = "https://www.marinespecies.org/rest"
HEADERS = {"User-Agent": "kysthjelperne-dashboard/1.1 (University of Oslo citizen science; https://folkeforskning.uiocloud.no)",
           "Accept": "application/json"}
PAGE = 1000
MAX_RECORDS = 3000


def nfc(s):
    return unicodedata.normalize("NFC", s or "")


class Http:
    def __init__(self, delay=0.3):
        self.delay, self.dead = delay, {}

    def get(self, url, timeout=45, attempts=2):
        host = urllib.parse.urlparse(url).netloc
        if host in self.dead:
            return None, self.dead[host]
        last = None
        for i in range(attempts):
            try:
                with urllib.request.urlopen(urllib.request.Request(url, headers=HEADERS), timeout=timeout) as r:
                    raw = r.read()
                    time.sleep(self.delay)
                    return (json.loads(raw.decode("utf-8")) if raw.strip() else None), None
            except urllib.error.HTTPError as e:
                if e.code in (204, 404):
                    return None, None
                last = f"HTTP {e.code}"
                if e.code in (401, 403):
                    self.dead[host] = f"{last} (refused)"
                    return None, self.dead[host]
            except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as e:
                last = str(getattr(e, "reason", e))
            time.sleep(2 * (i + 1))
        return None, last


def aphia_id(http, name, info=None):
    """Accepted WoRMS AphiaID for a name (also for a synonym), or (None, error). Fills `info` with rank and habitat."""
    aid, err = http.get(f"{WORMS}/AphiaIDByName/{urllib.parse.quote(name)}?marine_only=false")
    if err:
        return None, err
    if not isinstance(aid, int) or aid <= 0:
        return None, None
    rec, err = http.get(f"{WORMS}/AphiaRecordByAphiaID/{aid}")
    if isinstance(rec, dict):
        if info is not None:
            info["rank"] = str(rec.get("rank") or "").lower()
            hab = [h for h, k in (("marine", "isMarine"), ("brackish", "isBrackish"), ("freshwater", "isFreshwater"),
                                  ("terrestrial", "isTerrestrial")) if rec.get(k) == 1]
            info["habitat"] = "+".join(hab)
        if rec.get("valid_AphiaID"):
            return rec["valid_AphiaID"], None
    return aid, None


def _num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def env_histogram(http, name, aid):
    """OBIS /statistics/env: number of records per sea-temperature bin (one fast request for all records of a taxon).
    -> (list of (temperature, count), error). The answer's layout is read defensively; [] if it is not understood."""
    q = {"taxonid": aid} if aid else {"scientificname": name}
    data, err = http.get(f"{OBIS}/statistics/env?" + urllib.parse.urlencode(q), timeout=60)
    if err:
        return [], err
    block = data.get("sst") if isinstance(data, dict) else None
    out = []
    if isinstance(block, list):
        for b in block:
            if isinstance(b, dict):
                t = next((_num(b[k]) for k in ("bin", "key", "value", "sst", "x") if k in b and _num(b[k]) is not None), None)
                c = next((_num(b[k]) for k in ("count", "records", "doc_count", "n", "y") if k in b and _num(b[k]) is not None), None)
            elif isinstance(b, (list, tuple)) and len(b) == 2:
                t, c = _num(b[0]), _num(b[1])
            else:
                t = c = None
            if t is not None and c and -3 <= t <= 40:
                out.append((t, c))
    elif isinstance(block, dict):
        out = [(_num(k), _num(v)) for k, v in block.items() if _num(k) is not None and _num(v)]
        out = [(t, c) for t, c in out if -3 <= t <= 40]
    return sorted(out), None


def weighted_pct(hist, p):
    """Percentile of binned data. OBIS gives the lower edge of each bin; the value is interpolated inside the bin
    (records spread evenly over the bin), so 5 °C-wide bins still give e.g. 7.8 °C and not just 5 or 10."""
    if not hist:
        return None
    edges = [t for t, _ in hist]
    width = min((b - a for a, b in zip(edges, edges[1:]) if b > a), default=1.0)
    total = sum(c for _, c in hist)
    target, acc = total * p / 100, 0.0
    for t, c in hist:
        if acc + c >= target:
            return t + width * ((target - acc) / c if c else 0.5)
        acc += c
    return hist[-1][0] + width


def sst_values(http, name, aid):
    """Sea surface temperatures of up to MAX_RECORDS OBIS records. -> (list, error)."""
    query = {"taxonid": aid} if aid else {"scientificname": name}
    vals, after = [], None
    while len(vals) < MAX_RECORDS:
        q = {**query, "fields": "id,sst", "size": PAGE}
        if after:
            q["after"] = after
        data, err = http.get(f"{OBIS}/occurrence?" + urllib.parse.urlencode(q))
        if err:
            return vals, err
        res = (data or {}).get("results", []) if isinstance(data, dict) else []
        for r in res:
            try:
                v = float(r.get("sst"))
            except (TypeError, ValueError):
                continue
            if -3 <= v <= 40:
                vals.append(v)
        if len(res) < PAGE:
            break
        after = res[-1].get("id")
        if not after:
            break
    return vals, None


def classify(median, warm, cold, rank="", habitat=""):
    """warm / cold / temperate, or unknown. Only species and genera that WoRMS calls marine are classified: a class or
    family covers too many species, and freshwater / land species are only recorded in the sea at its edges."""
    if median is None:
        return "unknown"
    if rank and rank not in CLASSIFY_RANKS:
        return "unknown"
    if habitat and "marine" not in habitat:
        return "unknown"
    return "warm" if median >= warm else ("cold" if median <= cold else "temperate")


def pct(vals, p):
    s = sorted(vals)
    return s[min(len(s) - 1, max(0, round(p / 100 * (len(s) - 1))))]


def read_csv(path):
    rows = {}
    if Path(path).exists():
        with open(path, encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f, delimiter=DELIM):
                if r.get("taxon"):
                    rows[nfc(r["taxon"])] = {c: nfc(r.get(c, "")) for c in COLS}
    return rows


def main():
    ap = argparse.ArgumentParser(description="Warm-water / cold-water species from OBIS sea temperatures.")
    ap.add_argument("--names", default=str(kc.DOCS_DIR / "taxon_names.csv"))
    ap.add_argument("--out", default=str(kc.DOCS_DIR / "species_traits.csv"))
    ap.add_argument("--warm", type=float, default=13.0, help="median °C at or above which a species counts as warm-water")
    ap.add_argument("--cold", type=float, default=7.0, help="median °C at or below which a species counts as cold-water")
    ap.add_argument("--min-records", type=int, default=20)
    ap.add_argument("--retry", action="store_true", help="ask again where there were too few records")
    ap.add_argument("--recheck", action="store_true", help="ask again for everything (manual values kept)")
    ap.add_argument("--delay", type=float, default=0.3)
    ap.add_argument("--limit", type=int, default=0, help="only this many lookups (test run)")
    ap.add_argument("--test-sources", action="store_true")
    args = ap.parse_args()
    if args.cold >= args.warm:
        sys.exit("ERROR: --cold must be lower than --warm")
    http = Http(args.delay)
    if args.test_sources:
        aid, err = aphia_id(http, "Gadus morhua")
        print("WoRMS:", aid if not err else f"NOT AVAILABLE - {err}")
        print("OBIS temperature summary (one request) ...", flush=True)
        t0 = time.time()
        hist, err = env_histogram(http, "Gadus morhua", aid)
        if hist:
            print(f"   {sum(c for _, c in hist):.0f} records, median {weighted_pct(hist, 50):.1f} °C  ({time.time() - t0:.0f} s)")
        else:
            print(f"   not usable ({err or 'answer not understood'}) - trying a sample of records ...", flush=True)
            t0 = time.time()
            vals, err = sst_values(http, "Gadus morhua", aid)
            print("   " + (f"{len(vals)} records, median {statistics.median(vals):.1f} °C  ({time.time() - t0:.0f} s)" if vals else f"NOT AVAILABLE - {err or 'no records'}"))
        return
    if not Path(args.names).exists():
        sys.exit(f"ERROR: {args.names} not found - run fetch_taxon_names.py first")

    with open(args.names, encoding="utf-8-sig", newline="") as f:
        names = [r for r in csv.DictReader(f, delimiter=DELIM) if r.get("taxon")]
    rows = read_csv(args.out)
    for n in names:
        t = nfc(n["taxon"])
        if t not in rows:
            rows[t] = {c: "" for c in COLS}
            rows[t].update(taxon=t, scientific_name=n.get("scientific_name") or t.replace("_", " "))

    def needs(r):
        if r["source"] == "manual" or " / " in r["scientific_name"]:
            return False
        if args.recheck or r["source"] in ("", "error"):
            return True
        if r["source"] == "OBIS" and not r.get("rank") and not r.get("habitat") and r.get("aphia_id"):
            return True                                   # looked up by an older version of this script
        return args.retry and r["thermal_group"] == "unknown"

    todo = [r for r in rows.values() if needs(r)]
    if args.limit:
        todo = todo[: args.limit]
    print(f"Reading sea temperatures for {len(todo)} taxa from OBIS (this takes a while) ...", flush=True)
    problems = []
    for i, r in enumerate(todo, 1):
        name = r["scientific_name"]
        info = {}
        aid, err = aphia_id(http, name, info)
        if err:
            problems.append(f"{name}: WoRMS {err} (asked again next run)")
            r.update(source="error", checked=date.today().isoformat())
            continue
        r["rank"], r["habitat"] = info.get("rank", ""), info.get("habitat", "")
        r["checked"] = date.today().isoformat()
        r["aphia_id"] = str(aid or "")
        hist, err = env_histogram(http, name, aid)
        n_hist = sum(c for _, c in hist)
        if n_hist >= args.min_records:
            r.update(sst_median=f"{weighted_pct(hist, 50):.1f}", sst_p10=f"{weighted_pct(hist, 10):.1f}",
                     sst_p90=f"{weighted_pct(hist, 90):.1f}", n_records=str(int(n_hist)), source="OBIS")
            if i % 25 == 0:
                print(f"   {i} / {len(todo)}", flush=True)
            continue
        vals, err = sst_values(http, name, aid)          # fallback: a sample of the records themselves
        if err and not vals:
            r.update(source="error", thermal_group="")
            problems.append(f"{name}: OBIS {err}")
        elif len(vals) >= args.min_records:
            r.update(sst_median=f"{statistics.median(vals):.1f}", sst_p10=f"{pct(vals, 10):.1f}", sst_p90=f"{pct(vals, 90):.1f}",
                     n_records=str(len(vals)), source="OBIS")
        else:
            r.update(sst_median="", sst_p10="", sst_p90="", n_records=str(len(vals)), source="OBIS")
        if i % 25 == 0:
            print(f"   {i} / {len(todo)}", flush=True)

    # (re)classify everything with the current limits; manual values are kept
    for r in rows.values():
        if r["source"] == "manual":
            continue
        if " / " in r["scientific_name"]:
            r["thermal_group"] = ""
            continue
        if r["source"] == "OBIS":
            r["thermal_group"] = classify(float(r["sst_median"]) if r["sst_median"] else None, args.warm, args.cold,
                                          r.get("rank", ""), r.get("habitat", ""))

    with open(args.out, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COLS, delimiter=DELIM)
        w.writeheader()
        for k in sorted(rows, key=str.lower):
            w.writerow(rows[k])
    st = Counter(r["thermal_group"] or "not classified" for r in rows.values())
    print("\n============ SPECIES TEMPERATURE ============")
    print(f"Limits: warm >= {args.warm} °C, cold <= {args.cold} °C (median sea surface temperature of OBIS records)")
    print("All taxa: " + ", ".join(f"{k} {v}" for k, v in st.most_common()))
    for g in ("warm", "cold"):
        lst = sorted((r for r in rows.values() if r["thermal_group"] == g), key=lambda r: -float(r["sst_median"] or 0))
        if lst:
            print(f"{g.capitalize()}-water ({len(lst)}): " + ", ".join(f"{r['scientific_name']} {r['sst_median']}" for r in lst[:25]))
    if http.dead:
        print("Refused by: " + "; ".join(f"{h} ({w})" for h, w in http.dead.items()))
    for p in list(dict.fromkeys(problems))[:10]:
        print("   ", p)
    print(f"Written: {args.out}")
    print("=============================================")


if __name__ == "__main__":
    main()
