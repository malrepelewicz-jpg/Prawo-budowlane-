#!/usr/bin/env python3
"""Separate project register: Sejm API and official Gov.pl consultation CSV."""
import csv
import io
import json
import re
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from bs4 import BeautifulSoup
from update_legislation import category

OUT = Path("data/projects.json")
SEJM = "https://api.sejm.gov.pl/sejm/term10/processes"
GOV = {
    "consultations": "https://www.gov.pl/web/konsultacje/konsultacje-w-toku",
    "closed_consultations": "https://www.gov.pl/web/konsultacje/konsultacje-zakonczone",
}
def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Legal-monitor/1.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8-sig")

def safe_url(url):
    u = urllib.parse.urlsplit(url)
    return u.scheme == "https" and u.hostname in {
        "legislacja.gov.pl", "legislacja.rcl.gov.pl", "www.gov.pl",
        "api.sejm.gov.pl", "www.sejm.gov.pl", "sejm.gov.pl", "eli.gov.pl"
    }

def sejm():
    result = []
    offset = 0
    while True:
        params = urllib.parse.urlencode({"offset": offset, "limit": 100,
            "documentType": "projekt ustawy", "sort_by": "-lastModified"})
        rows = json.loads(fetch(SEJM + "?" + params))
        if not isinstance(rows, list):
            raise ValueError("Unexpected Sejm response")
        for p in rows:
            title = p.get("title", "")
            area = category(title)
            if not area or not p.get("number"):
                continue
            number = str(p["number"])
            ident = "sejm/10/" + number
            rcl = p.get("rclNum")
            eli = p.get("ELI")
            if eli and not str(eli).startswith("DU/"):
                eli = None
            if eli:
                stage = "Opublikowano akt — sprawdź obowiązywanie w ELI"
            elif p.get("closureDate"):
                stage = "Postępowanie zakończone — sprawdź wynik"
            elif p.get("passed") is True:
                stage = "Uchwalono — nie oznacza wejścia w życie"
            else:
                stage = "W toku prac sejmowych"
            rcl_link = next((l["href"] for l in p.get("links", []) if
                isinstance(l, dict) and safe_url(l.get("href", "")) and
                urllib.parse.urlsplit(l["href"]).hostname in
                ("legislacja.gov.pl", "legislacja.rcl.gov.pl")), None)
            result.append({"id": ident, "source": "Sejm", "title": title,
                "area": area, "number": "Druk " + number, "rcl_number": rcl,
                "stage": stage, "date": p.get("documentDate"),
                "changed_at": p.get("changeDate"), "closed_at": p.get("closureDate"),
                "official_url": SEJM + "/" + urllib.parse.quote(number, safe=""),
                "rcl_url": rcl_link, "eli_url": "https://eli.gov.pl/eli/" + eli + "/ogl" if eli else None,
                "action": "Sprawdź przebieg prac, aktualne brzmienie i przepisy przejściowe."})
        if len(rows) < 100:
            break
        offset += len(rows)
        if offset > 10000:
            raise ValueError("Unexpected Sejm pagination")
    return result

def csv_payload(html):
    soup = BeautifulSoup(html, "html.parser")
    decoder = json.JSONDecoder()
    # Gov.pl register embeds a JSON object with the source CSV in its HTML.
    candidates = [str(x) for x in soup.find_all(string=True) if "sourceType" in str(x) and "data" in str(x)]
    candidates += [html]
    for chunk in candidates:
        for m in re.finditer(r'\{\s*"sourceType"\s*:', chunk):
            try:
                payload, _ = decoder.raw_decode(chunk[m.start():])
                data = payload.get("data")
                if isinstance(data, str) and "Nr w wykazie" in data and "Tytuł projektu" in data:
                    return data
            except (ValueError, AttributeError):
                continue
    raise ValueError("Gov.pl consultation register layout changed")

def gov(source, url):
    rows = csv.DictReader(io.StringIO(csv_payload(fetch(url))), delimiter=";")
    result = []
    for p in rows:
        raw = (p.get("Tytuł projektu") or "").strip()
        match = re.fullmatch(r"\{(.*)\|(https://[^{}]+)\}", raw)
        if not match:
            continue
        title, link = match.groups()
        area = category(title)
        if not area or not safe_url(link):
            continue
        path = urllib.parse.urlsplit(link).path
        match_id = re.search(r"/projekt/(\d+)", path)
        if not match_id:
            continue
        result.append({"id": "rcl/" + match_id.group(1), "source": "Gov.pl / RCL",
            "title": title.strip(), "area": area,
            "number": p.get("Nr w wykazie"), "rcl_number": p.get("Nr w wykazie"),
            "authority": p.get("Wnioskodawca"),
            "stage": "Wykaz konsultacji w toku — zweryfikuj termin" if source == "consultations"
                else "Konsultacje zakończone — dalszy etap do sprawdzenia",
            "consultation_deadline": p.get("Termin zakończenia konsultacji"),
            "official_url": link, "listing_url": url,
            "action": "Sprawdź projekt, uzasadnienie, OSR oraz aktualne stanowisko RCL."})
    return result


def kprm(records):
    """Refresh individually tracked official government register pages."""
    result = []
    for old in records.values():
        if not old["id"].startswith("kprm/"):
            continue
        html = fetch(old["official_url"])
        soup = BeautifulSoup(html, "html.parser")
        decoder = json.JSONDecoder()
        found = None
        for chunk in [str(s) for s in soup.find_all(string=True) if '"register"' in str(s)] + [html]:
            for m in re.finditer(r'\{\s*"register"\s*:', chunk):
                try:
                    data, _ = decoder.raw_decode(chunk[m.start():])
                    columns = data.get("register", {}).get("columns", [])
                    fields = {col["header"]: col.get("value") or ", ".join(
                        str(v.get("value", "")) for v in col.get("dictionaryValues", []))
                        for col in columns if col.get("header")}
                    if fields.get("Numer projektu") == old.get("rcl_number"):
                        found = fields
                        break
                except (ValueError, AttributeError, TypeError):
                    continue
            if found:
                break
        if not found:
            raise ValueError("KPRM project page layout changed: " + old["id"])
        row = dict(old)
        row["planned_adoption"] = found.get("Planowany termin przyjęcia projektu przez RM")
        row["authority"] = found.get("Organ odpowiedzialny za opracowanie projektu") or row.get("authority")
        status = found.get("Status realizacji")
        withdrawal = found.get("Informacja o rezygnacji z prac nad projektem")
        row["stage"] = ("Wykaz RM: " + status + " — dalszy etap do weryfikacji") if status else "Wpis w wykazie prac RM; dalszy etap do weryfikacji"
        if withdrawal:
            row["stage"] = "Wykaz RM: informacja o rezygnacji — " + withdrawal
        result.append(row)
    return result

def main():
    now = datetime.now(timezone.utc).isoformat()
    old = json.loads(OUT.read_text(encoding="utf-8")) if OUT.exists() else {}
    records = {x["id"]: x for x in old.get("items", [])}
    statuses = {}
    # Closed first, then current consultations take precedence for the same project.
    sources = [("kprm", lambda: kprm(records)), ("sejm", sejm), ("closed_consultations", lambda: gov("closed_consultations", GOV["closed_consultations"])),
               ("consultations", lambda: gov("consultations", GOV["consultations"]))]
    for name, load in sources:
        try:
            rows = load()
            for row in rows:
                row["last_seen_at"] = now
                records[row["id"]] = row
            statuses[name] = {"status": "ok", "count": len(rows)}
        except Exception as exc:
            statuses[name] = {"status": "error", "message": str(exc)[:180]}
            print(name, "failed:", str(exc)[:180])
    # Historical records remain visible but not assumed still active.
    for row in records.values():
        row["seen_this_run"] = row.get("last_seen_at") == now
    data = {"updated_at": now, "sources": statuses,
        "notice": "Projekty nie są obowiązującym prawem. Wykaz konsultacji nie obejmuje wszystkich prac RCL; dane Sejmu mogą być niekompletne. Niewidziane w ostatnim pobraniu wpisy wymagają ponownej weryfikacji.",
        "items": sorted(records.values(), key=lambda x: (x.get("changed_at") or x.get("date") or x.get("last_seen_at") or ""), reverse=True)}
    OUT.parent.mkdir(exist_ok=True)
    tmp = OUT.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(OUT)
    print("Project register:", len(records), "records", statuses)

if __name__ == "__main__":
    main()
