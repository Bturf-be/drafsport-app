"""Ophaalrobot voor de Drafsport-app.

Haalt elke dag de komende koersen op van trotting.be (BE), ndr.nl (NL) en
hvtonline.de (DE) en zet ze in de tabel `koersen` van Supabase.

Nodig als omgevingsvariabelen (in GitHub: Settings > Secrets and variables > Actions):
  SUPABASE_URL          bv. https://mekwcgusgyyyypasdyqx.supabase.co
  SUPABASE_SECRET_KEY   de secret key (sb_secret_...) van het project

Zonder SUPABASE_SECRET_KEY draait de robot als proef: hij toont wat hij vindt
maar schrijft niets weg.
"""
import io
import json
import os
import re
import sys
import time
import unicodedata
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

BRUSSEL = ZoneInfo("Europe/Brussels")
BERLIJN = ZoneInfo("Europe/Berlin")
AMSTERDAM = ZoneInfo("Europe/Amsterdam")
VANDAAG = datetime.now(BRUSSEL).date()
HDR = {"User-Agent": "Drafsport-app koersenrobot (contact: github.com/Bturf-be/drafsport-app)"}
STARTS = []   # startlijsten van koersen waarin een paard uit de app loopt
KNOWN = set()  # genormaliseerde namen van de paarden in de app
S = requests.Session()
S.headers.update(HDR)


def get(url, binary=False):
    for poging in range(3):
        try:
            r = S.get(url, timeout=30)
            if r.status_code == 404:
                return None
            r.raise_for_status()
            time.sleep(0.5)  # vriendelijk blijven voor de sites
            return r.content if binary else r.text
        except requests.RequestException as e:
            print(f"  ! {url}: {e}", file=sys.stderr)
            time.sleep(3 * (poging + 1))
    return None


def norm(naam):
    t = unicodedata.normalize("NFKD", str(naam or "")).encode("ascii", "ignore").decode().lower()
    t = re.sub(r"\([^)]*\)", " ", t)
    return re.sub(r"[^a-z0-9]+", "", t)


def bewaar_start(koers, rijen, uur=None, afstand=None):
    if not any(norm(x["paard_naam"]) in KNOWN for x in rijen):
        return False
    gezien = set()
    for x in rijen:
        if x["paard_naam"] in gezien:
            continue
        gezien.add(x["paard_naam"])
        STARTS.append({"koers": koers, "nummer": x.get("nummer"), "paard_naam": x["paard_naam"], "menner": x.get("menner"),
                       "winsom": x.get("winsom"), "uur": uur, "afstand": x.get("afstand") or afstand,
                       "eigenaar": x.get("eigenaar"), "trainer": x.get("trainer"), "extra": x.get("extra")})
    return True


def getal(s):
    """'27.000' of '27000' of '2,5' -> float, of None."""
    if s is None:
        return None
    s = str(s).strip().replace("€", "").replace(" ", "")
    if not s or s in {"-", "--"}:
        return None
    if re.fullmatch(r"\d{1,3}(\.\d{3})+(,\d+)?", s):
        s = s.replace(".", "").replace(",", ".")
    else:
        s = s.replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return None


def tijdstip(d, hm, tz):
    h, m = re.split(r"[:.]", hm)[:2]
    return datetime(d.year, d.month, d.day, int(h), int(m), tzinfo=tz).isoformat()


# ---------------------------------------------------------------- België
def belgie():
    home = get("https://www.trotting.be/")
    if not home:
        return []
    soup = BeautifulSoup(home, "html.parser")
    dagen = {}
    for a in soup.select('a[href*="races/"]'):
        m = re.search(r"races/(\w+)/(\d{4}-\d{2}-\d{2})", a["href"])
        if not m:
            continue
        tr = a.find_parent("tr")
        naam = tr.find("td").get_text(" ", strip=True) if tr and tr.find("td") else m.group(1)
        dagen[(m.group(1), m.group(2))] = naam
    # de startpagina toont alleen de eerstvolgende dagen: ook de komende 4 weken nakijken
    banen = {c: n for (c, _), n in dagen.items()} or {"HIPP0025": "Mons"}
    banen.setdefault("HIPP0025", "Mons")
    for code, naam in banen.items():
        for i in range(29):
            dag = (VANDAAG + timedelta(days=i)).isoformat()
            dagen.setdefault((code, dag), naam)
    uit = []
    for (code, dag), baan in sorted(dagen.items(), key=lambda x: x[0][1]):
        d = date.fromisoformat(dag)
        if d < VANDAAG:
            continue
        html = get(f"https://www.trotting.be/races/{code}/{dag}")
        if not html:
            continue
        s = BeautifulSoup(html, "html.parser")
        for kaart in s.select("div.row[id]"):
            if not kaart["id"].isdigit():
                continue
            kop = kaart.find("h5")
            if not kop:
                continue
            m = re.match(r"\s*(\d{1,2}:\d{2})\s*-\s*(.+)", kop.get_text(" ", strip=True))
            uur, naam = (m.group(1), m.group(2)) if m else (None, kop.get_text(" ", strip=True))
            velden = {}
            for div in kaart.select(".card-body .col-12"):
                t = div.get_text(" ", strip=True)
                for sleutel in ["Definitie", "Prijzengeld", "Datum van het einde van de aangifte", "Koersuitschrijvingen", "Voorwaarden recul"]:
                    k = re.search(re.escape(sleutel) + r"\s*:\s*(.*?)(?=(Einde aangifte Jockey|Koersuitschrijvingen|Voorwaarden recul|$))", t)
                    if k and sleutel not in velden:
                        velden[sleutel] = k.group(1).strip()
            defi = velden.get("Definitie", "")
            afst = re.search(r"(\d{3,4})\s*m\b", defi)
            prijs = re.search(r"\(P\)\s*([\d.]+)\s*€", velden.get("Prijzengeld", ""))
            sl = re.search(r"(\d{2})-(\d{2})-(\d{4})\s+(\d{1,2}:\d{2})", velden.get("Datum van het einde van de aangifte", ""))
            sluiting = tijdstip(date(int(sl.group(3)), int(sl.group(2)), int(sl.group(1))), sl.group(4), BRUSSEL) if sl else None
            vw = velden.get("Koersuitschrijvingen", "")
            winst = [getal(x) for x in re.findall(r"Winst\s*⇒\s*([\d.]+)\s*€", vw)]
            lmin = [int(x) for x in re.findall(r"[Ll]eeftijd\s*(?:>=|=)\s*(\d+)", vw)]
            lmax = [int(x) for x in re.findall(r"[Ll]eeftijd\s*(?:<=|=)\s*(\d+)", vw)]
            gesl = "merrie" if re.search(r"\bmerrie", vw, re.I) else ("hengst/ruin" if re.search(r"\bhengst|\bruin", vw, re.I) else None)
            noot = [x for x in [
                "amateurs" if re.search(r"amateur", defi + naam, re.I) else "",
                "monté" if defi.lower().startswith("bereden") else "",
                "kwalificatiekoers" if "Kwalificatie" in defi else "",
                "nationaal: alleen Belgische paarden" if re.search(r"(^|-)\s*Nationaal\s*(-|$)", defi) else "",
                "Trotteurs Français" if "Paarden TF" in defi else "",
                ("recul: " + velden["Voorwaarden recul"]) if velden.get("Voorwaarden recul") else "",
            ] if x]
            tabel = kaart.find("table")
            if tabel:
                kol = [th.get_text(" ", strip=True).lower() for th in tabel.select("thead th")]
                deel = []
                for tr in tabel.select("tbody tr"):
                    td = [c.get_text(" ", strip=True) for c in tr.find_all("td")]
                    a = tr.find("a", href=re.compile(r"horses/"))
                    if not td or not a:
                        continue
                    off = len(td) - len(kol)
                    val = lambda naam: td[kol.index(naam) + off] if naam in kol and 0 <= kol.index(naam) + off < len(td) else None
                    deel.append({"nummer": int(td[0]) if td[0].isdigit() else None, "paard_naam": a.get_text(" ", strip=True),
                                 "menner": val("jockey"), "eigenaar": val("eigenaar"), "afstand": int(getal((val("afstand") or "").replace("m", "")) or 0) or None,
                                 "extra": " · ".join(x for x in [val("beslag") and "beslag " + val("beslag"), val("prestatie")] if x) or None})
                bewaar_start(f"be-{code}-{dag}-{kaart['id']}", deel, uur, int(afst.group(1)) if afst else None)
            uit.append({
                "id": f"be-{code}-{dag}-{kaart['id']}", "land": "BE", "baan": baan, "datum": dag,
                "sluiting": sluiting, "naam": (uur + " " if uur else "") + naam,
                "afstand": int(afst.group(1)) if afst else None,
                "leeftijd_min": max(lmin) if lmin else None, "leeftijd_max": min(lmax) if lmax else None,
                "leeftijd_max_merrie": None, "geslacht": gesl,
                "winsom_min": None, "winsom_max": min(w for w in winst if w is not None) if any(winst) else None,
                "prijs_winnaar": getal(prijs.group(1)) if prijs else None, "startgeld": None,
                "opmerking": "; ".join(noot) or None,
                "bron": f"https://www.trotting.be/races/{code}/{dag}#{kaart['id']}",
                "nationaliteit": "FR" if "Paarden TF" in defi else ("BE" if re.search(r"(^|-)\s*Nationaal\s*(-|$)", defi) else None),
            })
    return uit


# ---------------------------------------------------------------- Duitsland
BANEN_DE = {"bk": "Berlin-Karlshorst", "bm": "Berlin-Mariendorf", "di": "Dinslaken", "ge": "Gelsenkirchen",
            "hb": "Hamburg", "md": "München-Daglfing", "mg": "Mönchengladbach", "pk": "Pfarrkirchen", "sr": "Straubing"}


def leeftijd(t):
    m = re.search(r"(\d+)(?:\s*-\s*(\d+))?\s*j", t or "")
    return (int(m.group(1)), int(m.group(2) or m.group(1))) if m else (None, None)


def duitsland():
    uit = []
    for code, baan in BANEN_DE.items():
        lijst = get(f"https://www.hvtonline.de/{code}/ausschreibungen/")
        if not lijst:
            continue
        for dag in sorted(set(re.findall(rf"/{code}/ausschreibung/(\d{{8}})/", lijst))):
            d = datetime.strptime(dag, "%Y%m%d").date()
            if d < VANDAAG:
                continue
            url = f"https://www.hvtonline.de/{code}/ausschreibung/{dag}/"
            html = get(url)
            if not html:
                continue
            s = BeautifulSoup(html, "html.parser")
            tekst = s.get_text(" ", strip=True)
            sl = re.search(r"Starterangabe\D{0,40}?(\d{2})\.(\d{2})\.(\d{4})\s*(?:bis|um)\s*(\d{1,2}:\d{2})", tekst)
            sluiting = tijdstip(date(int(sl.group(3)), int(sl.group(2)), int(sl.group(1))), sl.group(4), BERLIJN) if sl else None
            dagnoot = "; ".join(h.get_text(" ", strip=True) for h in s.find_all("h3")
                                 if re.search(r"PMU-Rennen werden|Dotierung erhöht", h.get_text()))
            for blok in s.select("div.proppadding"):
                tabel = blok.find("table")
                if not tabel:
                    continue
                rijen = [[c.get_text(" ", strip=True) for c in tr.find_all(["td", "th"])] for tr in tabel.find_all("tr")]
                hoofd = next((r for r in rijen if len(r) >= 8 and re.match(r"([A-Z]{2}\d{4}|FSP\d*)$", r[0])), None)
                if not hoofd:
                    continue
                kwal = hoofd[0].startswith("FSP")
                nr, dot, alt_s, alt_h, kz, gws, start, dist = hoofd[:8]
                zusatz = hoofd[8] if len(hoofd) > 8 else ""
                rest = " ".join(" ".join(r) for r in rijen if r is not hoofd)
                titel = " / ".join(p.get_text(" ", strip=True) for p in blok.find_all("p", recursive=False)
                                   if "propfooter" not in (p.get("class") or []) and p.get_text(strip=True))
                voet = " ".join(p.get_text(" ", strip=True) for p in blok.select("p.propfooter"))
                wmin = wmax = None
                m = re.search(r"([\d.]+)\s*-\s*([\d.]+)\s*€", gws)
                if m:
                    wmin, wmax = getal(m.group(1)), getal(m.group(2))
                elif re.search(r"bis\s*([\d.]+)", gws):
                    wmax = getal(re.search(r"bis\s*([\d.]+)", gws).group(1))
                elif re.search(r"ab\s*([\d.]+)", gws):
                    wmin = getal(re.search(r"ab\s*([\d.]+)", gws).group(1))
                smin, smax = leeftijd(alt_s)
                hmin, hmax = leeftijd(alt_h)
                prijs = re.search(r"Rennpreisaufteilung:\s*(\d+)", rest)
                sg = re.search(r"Startgeld:\s*([\d.,]+)", rest)
                zul = re.findall(r"\d+ m (?:Zulage|Bandvorteil)[^|]*?Euro", rest)
                noot = [x for x in ["kwalificatie (open voor elk paard)" if kwal else "", titel, "Bandenstart" if start.strip() == "B" else "", " ".join(zul), voet, dagnoot] if x]
                uit.append({
                    "id": f"de-{code}-{dag}-{nr}", "land": "DE", "baan": baan, "datum": d.isoformat(),
                    "sluiting": sluiting, "naam": ("Qualifikation / Probelauf (" + nr + ")") if kwal else nr + (" (PMU)" if "PMU" in (kz + titel) else ""),
                    "afstand": int(getal(dist.replace("m", "")) or 0) or None,
                    "leeftijd_min": min(x for x in [smin, hmin] if x) if (smin or hmin) else None,
                    "leeftijd_max": hmax, "leeftijd_max_merrie": smax if smax != hmax else None,
                    "geslacht": None, "winsom_min": wmin, "winsom_max": wmax,
                    "prijs_winnaar": getal(prijs.group(1)) if prijs else None,
                    "startgeld": getal(sg.group(1)) if sg else None,
                    "opmerking": "; ".join(noot)[:1500] or None, "bron": url,
                    "nationaliteit": "FR" if kz.strip() == "TF" or "Trotteur" in titel else None,
                })
    return uit


def duitsland_starters():
    home = get("https://www.hvtonline.de/") or ""
    uit = []
    for code, dag in sorted(set(re.findall(r"/([a-z]{2})/starter/(\d{8})/", home))):
        d = datetime.strptime(dag, "%Y%m%d").date()
        if d < VANDAAG or code not in BANEN_DE:
            continue
        url = f"https://www.hvtonline.de/{code}/starter/{dag}/"
        html = get(url)
        if not html:
            continue
        s = BeautifulSoup(html, "html.parser")
        for tb in s.select("table.ksttable"):
            blok = tb.parent.parent if tb.parent else None
            if not blok:
                continue
            delen = [c.get_text(" ", strip=True) for c in blok.find_all(recursive=False) if not c.find("table")]
            kop = delen[0] if delen else ""
            m = re.match(r"\s*(\S+?)\s*(\d{1,2}:\d{2})\s*Uhr", kop)
            if not m or not m.group(1).isdigit():
                continue  # proeflopen overslaan
            nr, uur = m.group(1), m.group(2)
            info = delen[1] if len(delen) > 1 else ""
            titel = re.split(r"Dotierung:|Distanz:", info)[0].strip()
            dist = re.search(r"Distanz:\s*([\d.]+)\s*m", info)
            gws = re.search(r"Startsumme:\s*(.+?)(?:$|Sieg)", info)
            deel = []
            for tr in tb.find_all("tr"):
                td = [c.get_text(" ", strip=True) for c in tr.find_all("td")]
                if len(td) < 5 or not td[0].isdigit():
                    continue
                deel.append({"nummer": int(td[0]), "paard_naam": td[1], "menner": td[4], "winsom": getal(td[5]) if len(td) > 5 else None,
                             "extra": " · ".join(x for x in [td[2], td[3] and "record " + td[3]] if x)})
            kid = f"des-{code}-{dag}-{nr}"
            if bewaar_start(kid, deel, uur, int(getal(dist.group(1)) or 0) if dist else None):
                uit.append({"id": kid, "land": "DE", "baan": BANEN_DE[code], "datum": d.isoformat(), "sluiting": None,
                            "naam": f"R{nr} {titel}"[:200], "afstand": int(getal(dist.group(1)) or 0) if dist else None,
                            "leeftijd_min": None, "leeftijd_max": None, "leeftijd_max_merrie": None, "geslacht": None,
                            "winsom_min": None, "winsom_max": None, "prijs_winnaar": None, "startgeld": None,
                            "opmerking": ("startlijst; Startsumme " + gws.group(1).strip()) if gws else "startlijst",
                            "bron": url, "nationaliteit": None})
    return uit


# ---------------------------------------------------------------- Nederland
MAANDEN = {m: i for i, m in enumerate(["januari", "februari", "maart", "april", "mei", "juni", "juli", "augustus",
                                        "september", "oktober", "november", "december"], 1)}


def nl_datum(t):
    m = re.search(r"(\d{1,2})\s+([a-z]+)\s+(\d{4})", t)
    return date(int(m.group(3)), MAANDEN[m.group(2)], int(m.group(1))) if m and m.group(2) in MAANDEN else None


def nederland():
    import pdfplumber
    pagina = get("https://ndr.nl/?p=koersen")
    if not pagina:
        return []
    pdfs = sorted(set(re.findall(r"https://ndr\.nl/wp-content/uploads/\d{4}/\d{2}/Drafprogramma-[A-Za-z]+-\d{4}\.pdf", pagina)))
    uit = []
    for url in pdfs:
        data = get(url, binary=True)
        if not data:
            continue
        print(f"  NL: {url.rsplit('/', 1)[-1]}")
        regels = []
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            for pg in pdf.pages:
                w = sorted(pg.extract_words(keep_blank_chars=False), key=lambda x: (x["top"], x["x0"]))
                lijnen = []
                for x in w:
                    if lijnen and abs(x["top"] - lijnen[-1][0]["top"]) <= 4:
                        lijnen[-1].append(x)
                    else:
                        lijnen.append([x])
                regels.extend(lijnen)
        meeting = None
        noten = {}
        koersen = []

        def afsluiten():
            for k in koersen:
                refs = k.pop("_refs")
                extra = [noten[r] for r in refs if r in noten]
                k["opmerking"] = "; ".join([x for x in [k["opmerking"]] + extra if x])[:1500] or None
                uit.append(k)
            koersen.clear()
            noten.clear()

        for regel in regels:
            regel = sorted(regel, key=lambda x: x["x0"])
            tekst = " ".join(x["text"] for x in regel)
            kop = re.match(r"([A-ZÀ-Ý' -]{3,}),\s*\w+dag\s+(\d{1,2}\s+[a-z]+\s+\d{4})", tekst)
            if kop:
                afsluiten()
                d = nl_datum(kop.group(2))
                va = re.search(r"Vooraangifte tot:\s*\w+,?\s*(\d{1,2}\s+[a-z]+\s+\d{4}),?\s*tot\s*(\d{1,2}[.:]\d{2})", tekst)
                sl = tijdstip(nl_datum(va.group(1)), va.group(2), AMSTERDAM) if va and nl_datum(va.group(1)) else None
                meeting = {"baan": kop.group(1).strip().title(), "datum": d, "sluiting": sl}
                continue
            if not meeting:
                continue
            noot = re.match(r"\((\d+)\)\s*(.+)", tekst)
            if noot and regel[0]["x0"] < 40:
                noten[noot.group(1)] = (noten.get(noot.group(1), "") + " " + noot.group(2)).strip()
                continue
            if not (regel[0]["x0"] < 45 and re.fullmatch(r"\d{2}", regel[0]["text"])):
                continue
            kol = lambda a, b: " ".join(x["text"] for x in regel if a <= x["x0"] < b).strip()
            nr = regel[0]["text"]
            wmin, wmax = getal(kol(105, 145)), getal(kol(165, 198))
            rechts = kol(330, 2000)
            dm = re.match(r"([\d.]+)\s*/\s*([\d.]+)\s*(.*)", rechts)
            dot = f"prijzengeld € {dm.group(1)} als premiumkoers, € {dm.group(2)} als gewone koers (beslist na de inschrijvingen)" if dm else ""
            naam = (dm.group(3) if dm else rechts).strip()
            refs = re.findall(r"\((\d+)\)", naam)
            naam = re.sub(r"\s*\(\d+\)", "", naam).strip()
            if naam.startswith("(") and naam.endswith(")") and naam.count("(") == 1:
                naam = naam[1:-1]
            start = kol(250, 330)
            nat = kol(55, 105)
            if not meeting["datum"] or meeting["datum"] < VANDAAG:
                continue
            koersen.append({
                "id": f"nl-{meeting['baan'].lower()}-{meeting['datum'].isoformat()}-{nr}", "land": "NL",
                "baan": meeting["baan"], "datum": meeting["datum"].isoformat(), "sluiting": meeting["sluiting"],
                "naam": f"{nr} {naam or 'Koers'}", "afstand": int(getal(kol(198, 250)) or 0) or None,
                "leeftijd_min": None, "leeftijd_max": None, "leeftijd_max_merrie": None, "geslacht": None,
                "winsom_min": (wmin * 1000) if wmin else None, "winsom_max": (wmax * 1000) if wmax is not None else None,
                "prijs_winnaar": None, "startgeld": None,
                "opmerking": "; ".join(x for x in ["Trotteurs Français" if "TF" in nat else "", start.replace("mon", "monté"), dot] if x),
                "bron": url, "_refs": refs, "nationaliteit": "FR" if "TF" in nat else None,
            })
        afsluiten()
    return uit


# ---------------------------------------------------------------- Opslaan
def opslaan(rijen, land, begin):
    url = os.environ.get("SUPABASE_URL", "https://mekwcgusgyyyypasdyqx.supabase.co").rstrip("/")
    sleutel = os.environ.get("SUPABASE_SECRET_KEY")
    if not sleutel:
        print(f"  (proef) {land}: {len(rijen)} koersen niet weggeschreven")
        return
    h = {"apikey": sleutel, "Content-Type": "application/json", "Prefer": "resolution=merge-duplicates,return=minimal"}
    for i in range(0, len(rijen), 200):
        r = requests.post(f"{url}/rest/v1/koersen?on_conflict=id", headers=h, data=json.dumps(rijen[i:i + 200]), timeout=60)
        if r.status_code >= 300:
            raise SystemExit(f"Supabase weigerde {land}: {r.status_code} {r.text[:300]}")
    # koersen die niet meer op de site staan (geschrapt of hernummerd) weghalen
    r = requests.delete(f"{url}/rest/v1/koersen", headers=h, timeout=60, params={
        "land": f"eq.{land}", "datum": f"gte.{VANDAAG.isoformat()}", "bijgewerkt": f"lt.{begin}"})
    if r.status_code >= 300:
        print(f"  ! opruimen {land}: {r.status_code} {r.text[:200]}", file=sys.stderr)
    print(f"  {land}: {len(rijen)} koersen opgeslagen")


def main():
    begin = datetime.now(timezone.utc).isoformat()
    fouten = 0
    url = os.environ.get("SUPABASE_URL", "https://mekwcgusgyyyypasdyqx.supabase.co").rstrip("/")
    sleutel = os.environ.get("SUPABASE_SECRET_KEY")
    h = {"apikey": sleutel or "", "Content-Type": "application/json"}
    if sleutel:
        r = requests.get(f"{url}/rest/v1/paarden", headers=h, params={"select": "naam"}, timeout=60)
        KNOWN.update(norm(x["naam"]) for x in (r.json() if r.ok else []) if x.get("naam"))
    else:
        KNOWN.update(norm(x) for x in os.environ.get("PROEF_PAARDEN", "").split(",") if x)
    print(f"{len(KNOWN)} paarden uit de app")
    for land, f in [("BE", belgie), ("NL", nederland), ("DE", lambda: duitsland() + duitsland_starters())]:
        print(f"{land} ophalen…")
        try:
            rijen = f()
        except Exception as e:  # één land mag de rest niet tegenhouden
            print(f"  ! {land} mislukt: {e!r}", file=sys.stderr)
            fouten += 1
            continue
        for r in rijen:
            r["bijgewerkt"] = datetime.now(timezone.utc).isoformat()
        uniek = list({r["id"]: r for r in rijen}.values())
        for r in uniek[:3]:
            print("   ", r["datum"], r["baan"], r["naam"], "| sluit", r["sluiting"], "| winsom", r["winsom_min"], "-", r["winsom_max"])
        if not uniek:
            print(f"  ! {land}: niets gevonden, database niet aangeraakt")
            fouten += 1
            continue
        opslaan(uniek, land, begin)
    # startlijsten van de eigen paarden
    print(f"Startlijsten: {len(STARTS)} deelnemers in {len(set(x['koers'] for x in STARTS))} koersen")
    if sleutel and STARTS:
        ids = sorted(set(x["koers"] for x in STARTS))
        for i in range(0, len(ids), 50):
            requests.delete(f"{url}/rest/v1/startlijsten", headers=h, timeout=60, params={"koers": "in.(" + ",".join(ids[i:i + 50]) + ")"})
        r = requests.post(f"{url}/rest/v1/startlijsten", headers={**h, "Prefer": "return=minimal"}, data=json.dumps(STARTS), timeout=60)
        if r.status_code >= 300:
            print(f"  ! startlijsten: {r.status_code} {r.text[:300]}", file=sys.stderr)
    for x in STARTS[:5]:
        print("   ", x["koers"], x["nummer"], x["paard_naam"], x["menner"], x["uur"])
    # oude koersen (meer dan een week voorbij) opruimen
    if sleutel:
        requests.delete(f"{url}/rest/v1/koersen", headers=h, timeout=60,
                        params={"datum": f"lt.{(VANDAAG - timedelta(days=7)).isoformat()}"})
    if fouten == 3:
        raise SystemExit("Geen enkel land gelukt")


if __name__ == "__main__":
    main()
