#!/usr/bin/env python3
"""
match_alien_species.py  -  mark the species in the eDNA data that are on the Norwegian alien species list
                           (Fremmedartslista 2023, Artsdatabanken) -> docs/alien_species.csv

USAGE
    (MAIN script. Run fetch_taxon_names.py first: the species list is taken from docs/taxon_names.csv.)
    python match_alien_species.py                         uses reference/fremmedartslista-2023.xlsx
    python match_alien_species.py --list <file.xlsx>      another export of the list

THE LIST
    Export it from https://lister.artsdatabanken.no/fremmedartslista/2023 with the "Eksporter" button and save it as
    reference/fremmedartslista-2023.xlsx (the file is public, CC BY 4.0: fine to commit). Clear all filters before
    exporting to get every species group; an export with the filter "Marint" only has the marine species.

WHAT IS MATCHED
    * The scientific name of every taxon (and the accepted name from taxon_names.csv, so old names also match).
    * Assessments for "Fastlands-Norge med havområder" are used; Svalbard only if there is no mainland assessment.
    * Species that the list calls "Ikke fremmed" (not alien) or "Tidligere feilbestemt" (earlier misidentified)
      are left out.
    * With --worms (default on): every name on the list is also looked up in WoRMS, and its accepted name and synonyms
      are matched too. So a species that the list calls by an older (or newer) name than NCBI is still found.
      The answers are kept in reference/fremmedartslista_worms.json, so only new names are asked next time.
    * Mixed LCA hits ("Acartia hudsonica / Acartia tonsa"): if one of the candidate species is on the list, the taxon
      is marked "maybe" - the marker sequence cannot tell which of the species it was.

OUTPUT  docs/alien_species.csv  (read by the website: a small badge next to the species name)
    taxon; scientific_name; match (alien | maybe); listed_name; listed_common_name; risk_2023; alien_status;
    establishment; area; assessment_id; url
"""
import argparse
import csv
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import sys
import unicodedata
from pathlib import Path

import kyst_common as kc
from build_edna_dataset import read_xlsx

DELIM = ";"
COLS = ["taxon", "scientific_name", "match", "listed_name", "listed_common_name", "risk_2023", "alien_status",
        "establishment", "area", "assessment_id", "url"]
RISK_ORDER = {"SE": 6, "HI": 5, "PH": 4, "LO": 3, "NK": 2, "NR": 1}
NOT_ALIEN = {"ikke fremmed", "tidligere feilbestemt"}
MAINLAND = "fastlands-norge"
URL = "https://lister.artsdatabanken.no/fremmedartslista/2023/{}"
NEED = {"id": "Id for vurderingen", "area": "Vurderingsområde", "name": "Vitenskapelig navn",
        "common": "Populærnavn", "status": "Fremmedartsstatus", "est": "Etableringsklasse", "risk": "Risikokategori 2023"}


def key(name):
    """Comparable name: NFC, no subgenus '(Charybdis)', no hybrid sign spacing, lower case, single spaces."""
    s = unicodedata.normalize("NFC", str(name or ""))
    s = re.sub(r"\s*\([A-Z][a-z]+\)\s*", " ", s)                 # Charybdis (Charybdis) japonica -> Charybdis japonica
    s = s.replace("×", "x ").replace("_", " ")
    return re.sub(r"\s+", " ", s).strip().lower()


def read_list(path):
    rows = read_xlsx(path, "Vurderinger")
    if not rows:
        sys.exit(f"ERROR: no sheet 'Vurderinger' in {path} - is this an export of Fremmedartslista 2023?")
    head = [str(h or "").strip() for h in rows[0]]
    missing = [v for v in NEED.values() if v not in head]
    if missing:
        sys.exit(f"ERROR: {path} has no column(s) {missing}. Columns found: {head}")
    ix = {k: head.index(v) for k, v in NEED.items()}
    by_name = {}
    for r in rows[1:]:
        g = lambda k: str(r[ix[k]] if ix[k] < len(r) and r[ix[k]] is not None else "").strip()
        if not g("name") or g("status").lower() in NOT_ALIEN:
            continue
        a = dict(id=g("id"), area=g("area"), name=g("name"), common=g("common"), status=g("status"),
                 est=g("est"), risk=g("risk"))
        k = key(a["name"])
        old = by_name.get(k)
        # prefer the mainland assessment; then the higher risk
        rank = lambda x: (MAINLAND in x["area"].lower(), RISK_ORDER.get(x["risk"], 0))
        if old is None or rank(a) > rank(old):
            by_name[k] = a
    return by_name


WORMS = "https://www.marinespecies.org/rest"
HEADERS = {"User-Agent": "kysthjelperne-dashboard/1.1 (University of Oslo citizen science; https://folkeforskning.uiocloud.no)",
           "Accept": "application/json"}


def worms_get(url):
    for i in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=HEADERS), timeout=40) as r:
                raw = r.read()
                time.sleep(0.2)
                return (json.loads(raw.decode("utf-8")) if raw.strip() else None), None
        except urllib.error.HTTPError as e:
            if e.code in (204, 404):
                return None, None
            if e.code in (401, 403):
                return None, f"HTTP {e.code}"
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as e:
            err = str(getattr(e, "reason", e))
        time.sleep(1.5 * (i + 1))
    return None, "no answer"


def worms_names(name):
    """Accepted name + all synonyms of a name in WoRMS -> (list of names, error)."""
    aid, err = worms_get(f"{WORMS}/AphiaIDByName/{urllib.parse.quote(name)}?marine_only=false")
    if err or not isinstance(aid, int) or aid <= 0:
        return [], err
    rec, err = worms_get(f"{WORMS}/AphiaRecordByAphiaID/{aid}")
    valid = rec.get("valid_AphiaID") if isinstance(rec, dict) and rec.get("valid_AphiaID") else aid
    out = [rec.get("valid_name")] if isinstance(rec, dict) and rec.get("valid_name") else []
    syn, err = worms_get(f"{WORMS}/AphiaSynonymsByAphiaID/{valid}")
    out += [x.get("scientificname") for x in (syn or []) if isinstance(x, dict) and x.get("scientificname")]
    return [n for n in out if n], err


def add_worms_synonyms(listed, cache_path):
    """Add WoRMS accepted names and synonyms of every listed species as extra keys (cached on disk)."""
    cache = {}
    if cache_path.exists():
        try:
            cache = json.loads(cache_path.read_text(encoding="utf-8"))
        except ValueError:
            cache = {}
    todo = [a["name"] for a in listed.values() if a["name"] not in cache]
    if todo:
        print(f"Asking WoRMS for synonyms of {len(todo)} listed species (kept in {cache_path.name}) ...")
    errors = 0
    for i, name in enumerate(todo, 1):
        names, err = worms_names(name)
        if err and not names:
            errors += 1
            if errors >= 5 and errors == i:
                print(f"   WoRMS does not answer ({err}) - matching on the list's own names only")
                break
            continue
        cache[name] = names
        if i % 50 == 0:
            print(f"   {i} / {len(todo)}")
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(json.dumps(cache, ensure_ascii=False, indent=0, sort_keys=True), encoding="utf-8")
    added = 0
    for a in list(listed.values()):
        for n in cache.get(a["name"], []):
            k = key(n)
            if k and k not in listed:
                listed[k] = {**a, "via": n}
                added += 1
    return added


def main():
    ap = argparse.ArgumentParser(description="Mark species on Fremmedartslista 2023.")
    ap.add_argument("--list", default=str(kc.HOME_DIR / "reference" / "fremmedartslista-2023.xlsx"))
    ap.add_argument("--names", default=str(kc.DOCS_DIR / "taxon_names.csv"))
    ap.add_argument("--out", default=str(kc.DOCS_DIR / "alien_species.csv"))
    ap.add_argument("--no-worms", action="store_true", help="only match the names exactly as they are on the list")
    args = ap.parse_args()
    if not Path(args.list).exists():
        sys.exit(f"ERROR: {args.list} not found. Export the list from https://lister.artsdatabanken.no/fremmedartslista/2023 "
                 "(button 'Eksporter') and save it there, or give --list <file>.")
    if not Path(args.names).exists():
        sys.exit(f"ERROR: {args.names} not found - run fetch_taxon_names.py first")
    listed = read_list(args.list)
    n_listed = len(listed)
    if not args.no_worms:
        added = add_worms_synonyms(listed, Path(args.list).with_name("fremmedartslista_worms.json"))
        print(f"WoRMS: {added} extra names (synonyms / accepted names) for the listed species")
    out, renamed = [], []
    with open(args.names, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f, delimiter=DELIM):
            taxon = r.get("taxon", "")
            sci = r.get("scientific_name") or taxon.replace("_", " ")
            alts = [a.strip() for a in sci.split(" / ") if a.strip()]
            hits = []
            for a in alts:
                hit = listed.get(key(a))
                if hit is None and len(alts) == 1 and r.get("accepted_name"):
                    hit = listed.get(key(re.sub(r"\s+[A-Z(].*$", "", r["accepted_name"])))
                if hit:
                    hits.append(hit)
                    if hit.get("via"):
                        renamed.append(f"{a} = {hit['name']} on the list")
            if not hits:
                continue
            best = max(hits, key=lambda x: RISK_ORDER.get(x["risk"], 0))
            out.append({"taxon": taxon, "scientific_name": sci, "match": "alien" if len(alts) == 1 else "maybe",
                        "listed_name": best["name"], "listed_common_name": best["common"], "risk_2023": best["risk"],
                        "alien_status": best["status"], "establishment": best["est"], "area": best["area"],
                        "assessment_id": best["id"], "url": URL.format(best["id"]) if best["id"].isdigit() else ""})
    out.sort(key=lambda x: (-RISK_ORDER.get(x["risk_2023"], 0), x["scientific_name"].lower()))
    with open(args.out, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COLS, delimiter=DELIM)
        w.writeheader()
        w.writerows(out)
    print("============ FREMMEDARTSLISTA 2023 ============")
    print(f"List: {args.list} ({n_listed} alien taxa)")
    print(f"Found in the data: {sum(x['match'] == 'alien' for x in out)} taxa, "
          f"plus {sum(x['match'] == 'maybe' for x in out)} mixed hits that may include an alien species")
    for x in out:
        print(f"   {x['risk_2023'] or '--':3s} {x['match']:6s} {x['scientific_name'][:70]}  ({x['alien_status']})")
    if renamed:
        print("Matched through a synonym: " + "; ".join(sorted(set(renamed))))
    print(f"Written: {args.out}")
    print("===============================================")


if __name__ == "__main__":
    main()
