#!/usr/bin/env python3
"""Build a persistent register of published acts from the official ELI API."""
import json
import re
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

OUT = Path("data/legislation.json")
API = "https://api.sejm.gov.pl/eli/acts"
AREAS = {
    "Prawo budowlane": ("prawo budowlane", "prawa budowlanego", "warunków technicznych, jakim powinny odpowiadać budynki", "warunków technicznych użytkowania budynków", "zakresu i formy projektu budowlanego", "nadzoru budowlanego", "samorządach zawodowych architektów", "książki obiektu budowlanego"),
    "Prawo deweloperskie": ("deweloperskim funduszu gwarancyjnym", "ochronie praw nabywcy lokalu", "sprzedaży lokali mieszkalnych i domów jednorodzinnych", "mieszkaniowego rachunku powierniczego"),
    "Umowy o roboty budowlane": ("kodeks cywilny", "kodeksu cywilnego", "roboty budowlane", "robót budowlanych"),
    "Wspólnoty mieszkaniowe": ("własności lokali", "własność lokali", "spółdzielniach mieszkaniowych"),
    "Planowanie przestrzenne": ("planowaniu i zagospodarowaniu przestrzennym", "planowania przestrzennego", "zagospodarowania przestrzennego", "planów ogólnych gmin"),
    "Ochrona ludności i bezpieczeństwo budynków": ("ochronie ludności i obronie cywilnej", "budowli ochronnych", "budowle ochronne", "ochrony przeciwpożarowej budynków"),
}
NOTICE = ("Rejestr opublikowanych aktów oparty na ELI/Dz.U. "
          "Metadane urzędowe nie zastępują analizy przepisów przejściowych. "
          "Teksty jednolite są wyodrębnione; projekty RCL i Sejmu wymagają odrębnej weryfikacji.")

def get_json(url):
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "Legal-monitor/1.0"})
    with urllib.request.urlopen(req, timeout=20) as response:
        return json.load(response)

def category(title):
    t = title.casefold()
    # Prefer the specialised category if several statutes are named.
    order = ("Ochrona ludności i bezpieczeństwo budynków", "Prawo deweloperskie",
             "Wspólnoty mieszkaniowe", "Planowanie przestrzenne",
             "Prawo budowlane", "Umowy o roboty budowlane")
    return next((a for a in order if any(k in t for k in AREAS[a])), None)

def identifier(act):
    try:
        year, pos = int(act["year"]), int(act["pos"])
        if act.get("publisher") != "DU" or year < 1900 or pos < 1:
            return None
        return f"DU/{year}/{pos}"
    except (KeyError, ValueError, TypeError):
        return None

def record(act, old, today):
    ident = identifier(act)
    title = act.get("title", "")
    area = old.get("area") or category(title)
    if not ident or not area or not title or not act.get("promulgation"):
        return None
    kind = act.get("type", "")
    if kind == "Obwieszczenie" and "jednolitego tekstu" in title.casefold():
        kind = "Tekst jednolity"
    if kind not in ("Ustawa", "Rozporządzenie", "Tekst jednolity"):
        return None
    out = dict(old)
    out.update({
        "id": ident, "title": old.get("title") or title, "official_title": title,
        "area": area, "act_number": act.get("displayAddress") or
        "Dz.U. " + ident.split("/")[1] + " poz. " + ident.split("/")[2],
        "act_date": act.get("announcementDate"),
        "published": act["promulgation"], "publication_date": act["promulgation"],
        "effective_date": None if kind == "Tekst jednolity" else act.get("entryIntoForce"),
        "kind": kind, "stage": act.get("status") or "Status nieustalony w ELI",
        "official_document_url": "https://eli.gov.pl/eli/" + ident + "/ogl",
        "verification": "Potwierdzone metadane ELI; zakres zastosowania wymaga analizy",
        "last_verified_at": today,
    })
    if act.get("comments"):
        out["official_remarks"] = act["comments"]
    if act.get("legalStatusDate"):
        out["legal_status_date"] = act["legalStatusDate"]
    out.setdefault("priority", "Do oceny")
    out.setdefault("affected_entities", None)
    out.setdefault("action", "Przeanalizuj tekst urzędowy, przepisy przejściowe i znaczenie dla klientów.")
    out.setdefault("practical_impact", None)
    out.setdefault("additional_effective_dates", [])
    out.setdefault("legal_basis", None)
    out.setdefault("transitional_provisions", None)
    return out

def main():
    now = datetime.now(timezone.utc)
    today = now.date().isoformat()
    cutoff = (now.date() - timedelta(days=45)).isoformat()
    previous = json.loads(OUT.read_text(encoding="utf-8"))
    # Retain all official records irrespective of publication or effective date.
    existing = {x["id"]: x for x in previous.get("items", [])
                if re.fullmatch(r"DU/\d{4}/\d+", x.get("id", ""))}
    failures, ok = [], 0
    # Refresh the metadata of previously known acts; preserve editorial notes.
    for ident, old in list(existing.items()):
        try:
            a = get_json(API + "/" + ident)
            new = record(a, old, today)
            if new is None:
                raise ValueError("Unexpected ELI metadata")
            existing[ident] = new
            ok += 1
        except Exception as exc:
            failures.append(ident)
            print("ELI refresh failed:", ident, str(exc)[:150])
    # Search by official publication date, with an overlap for delayed updates.
    for area, terms in AREAS.items():
        for term in terms:
            offset = 0
            try:
                while True:
                    query = urllib.parse.urlencode({"publisher": "DU", "title": term,
                        "pubDateFrom": cutoff, "pubDateTo": today, "limit": 50, "offset": offset})
                    result = get_json(API + "/search?" + query)
                    acts = result["items"]
                    if not isinstance(acts, list):
                        raise ValueError("Unexpected search response")
                    ok += 1
                    for a in acts:
                        ident = identifier(a)
                        if not ident or ident in existing:
                            continue
                        # Search results may omit fields; fetch canonical metadata.
                        try:
                            detail = get_json(API + "/" + ident)
                            new = record(detail, {}, today)
                            if new:
                                existing[ident] = new
                        except Exception as exc:
                            failures.append(ident)
                            print("ELI detail failed:", ident, str(exc)[:150])
                    if len(acts) < 50:
                        break
                    offset += len(acts)
            except Exception as exc:
                failures.append(term)
                print("ELI search failed:", term, str(exc)[:150])
    if not ok:
        raise SystemExit("ELI niedostępne — zachowano poprzedni indeks.")
    data = {"updated_at": now.isoformat(), "notice": NOTICE,
            "source": "ELI API (Sejm)", "refresh_status": "częściowy" if failures else "pełny",
            "failed_queries": failures,
            "items": sorted(existing.values(), key=lambda x: (x.get("publication_date") or "", x["id"]), reverse=True)}
    temporary = OUT.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(OUT)
    print("ELI register:", len(existing), "records;", len(failures), "failed requests")

if __name__ == "__main__":
    main()
