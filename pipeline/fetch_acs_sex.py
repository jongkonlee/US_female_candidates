"""Employment and education by sex for each U.S. House district, from the American Community Survey (ACS) 1-year
estimates, for the ACS year each Congress's district file uses (data/static/districts/{congress}.json: 111 = 2009,
112 = 2011, ... 118 = 2023, 119 = 2024; the ACS reports districts as drawn for that Congress).

Tables: B23001 (sex by age by employment status, population 16+) and B15002 (sex by educational attainment, population
25+). The Census Bureau's API now asks for a key, so: with CENSUS_API_KEY set (a repository secret the owner adds;
this code never prints it) the tables come from api.census.gov; otherwise from Census Reporter's public API
(api.censusreporter.org, which serves the same ACS tables by release, e.g. acs2017_1yr). Runs in GitHub Actions
(workflow 'fetch district ACS by sex'), because the workspace cannot reach these sites.

Output: data/static/acs_sex_cd.csv, one row per district and Congress:
  congress, acs_year, state, district (0 = at-large), key ('ST-N', as in the district files),
  f_emp16 / m_emp16  employed (civilian employed + armed forces) per 100 women / men aged 16+
  f_lfpr16 / m_lfpr16  in the labor force per 100 women / men aged 16+
  f_emp2554 / m_emp2554  employed per 100 women / men aged 25-54
  f_ba25 / m_ba25  bachelor's degree or higher per 100 women / men aged 25+
  f_pop16, f_pop25  the bases for women
"""
import json
import os
import sys
import time
import urllib.parse

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import collect  # noqa: E402
from maps import FIPS  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "data", "static", "acs_sex_cd.csv")
YEARS = {111: 2009, 112: 2011, 113: 2013, 114: 2015, 115: 2017, 116: 2019, 117: 2021, 118: 2023, 119: 2024}
API = "https://api.census.gov/data/{y}/acs/acs1"
FIPS = dict(FIPS, **{"11": "DC"})
PRIME = ("25 to 29 years", "30 to 34 years", "35 to 44 years", "45 to 54 years")
BA = ("Bachelor's degree", "Master's degree", "Professional school degree", "Doctorate degree")


def jget(url):
    data, final, ctype = collect.get(url, accept="application/json")
    try:
        return json.loads(data.decode("utf-8"))
    except json.JSONDecodeError:
        raise SystemExit(f"not JSON from {url.split('&key=')[0]} (final {final}, {ctype}): {data[:300]!r}")


def labels(y, table):
    """variable -> label parts, e.g. B23001_007E -> ['Total', 'Male', '16 to 19 years', 'In labor force', 'Civilian', 'Employed']"""
    meta = jget(f"{API.format(y=y)}/groups/{table}.json")["variables"]
    out = {}
    for v, m in meta.items():
        if not v.endswith("E") or not v.startswith(table):
            continue
        parts = [p.strip().rstrip(":").strip() for p in m["label"].split("!!")]
        out[v] = [p for p in parts if p and p != "Estimate"]
    return out


CR = "https://api.censusreporter.org/1.0/data/show/acs{y}_1yr"


def cr_labels(meta):
    """Census Reporter column metadata (name + indent) -> label parts as in the Census API"""
    out, stack = {}, []
    for col, m in meta["columns"].items():
        lvl = int(m.get("indent") or 0)
        stack = stack[:lvl] + [str(m["name"]).strip().rstrip(":").strip()]
        out[col] = list(stack)
    return out


def cr_rows(got, tbl):
    rows = {}
    for gid, v in got["data"].items():
        if not gid.startswith("50000US") or len(gid) != 11:
            continue
        rows[(gid[7:9], gid[9:11])] = v[tbl]["estimate"]
    df = pd.DataFrame.from_dict(rows, orient="index")
    df.index = pd.MultiIndex.from_tuples(df.index, names=["state", "congressional district"])
    return df


def table_cr(y, tbl):
    """all districts in one call; if refused (too many geographies), state by state"""
    try:
        got = jget(f"{CR.format(y=y)}?table_ids={tbl}&geo_ids=500|01000US")
        if "error" in got:
            raise SystemExit(got["error"])
        return cr_rows(got, tbl), cr_labels(got["tables"][tbl])
    except SystemExit as e:
        print(y, tbl, "one call refused:", str(e)[:200], "- state by state", flush=True)
    parts, lab = [], None
    for fips in sorted(FIPS):
        got = jget(f"{CR.format(y=y)}?table_ids={tbl}&geo_ids=500|04000US{fips}")
        if "error" in got:
            raise SystemExit(f"{y} {tbl} {fips}: {got['error']}")
        lab = lab or cr_labels(got["tables"][tbl])
        parts.append(cr_rows(got, tbl))
        time.sleep(0.3)
    return pd.concat(parts), lab


def table(y, tbl):
    if not os.environ.get("CENSUS_API_KEY"):
        rows, lab = table_cr(y, tbl)
        return rows.apply(pd.to_numeric, errors="coerce"), lab
    lab = labels(y, tbl)
    cols = sorted(lab)
    rows = None
    for i in range(0, len(cols), 45):  # the API takes up to 50 variables a call
        part = cols[i:i + 45]
        q = urllib.parse.urlencode({"get": ",".join(part), "for": "congressional district:*", "in": "state:*", "key": os.environ["CENSUS_API_KEY"]})
        got = jget(f"{API.format(y=y)}?{q}")
        df = pd.DataFrame(got[1:], columns=got[0])
        df = df.set_index(["state", "congressional district"])
        rows = df if rows is None else rows.join(df)
        time.sleep(1)
    rows = rows.apply(pd.to_numeric, errors="coerce")
    return rows, lab


def pick(lab, test):
    return [v for v, p in lab.items() if test(p)]


def probe():
    """print what Census Reporter answers for a few releases and request forms (to see which releases it serves)"""
    import urllib.request
    tests = [f"https://api.censusreporter.org/1.0/data/show/{r}?table_ids=B15002&geo_ids={g}"
             for r in ("latest", "acs2023_1yr", "acs2021_1yr", "acs2019_1yr", "acs2017_1yr", "acs2015_1yr", "acs2013_1yr", "acs2011_1yr", "acs2009_1yr")
             for g in ("500|01000US", "50000US0101")]
    tests += ["https://api.censusreporter.org/1.0/data/show/latest?table_ids=B15002&geo_ids=04000US01",
              "https://api.censusreporter.org/1.0/table/B15002"]
    for u in tests:
        try:
            with urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": collect.UA}), timeout=60) as r:
                body = r.read()
                print("OK", r.status, u, body[:160], flush=True)
        except Exception as e:  # noqa: BLE001
            print("FAIL", u, type(e).__name__, str(e)[:120], flush=True)


def main():
    if os.environ.get("ACS_PROBE"):
        probe()
        return
    out = []
    for congress, y in YEARS.items():
        e, le = table(y, "B23001")
        b, lb = table(y, "B15002")
        for sex, s in (("Female", "f"), ("Male", "m")):
            pop16 = pick(le, lambda p, sex=sex: p[-1] == sex and len(p) == 2)
            ages = pick(le, lambda p, sex=sex: len(p) == 3 and p[1] == sex)
            emp = pick(le, lambda p, sex=sex: len(p) >= 4 and p[1] == sex and (p[-1] == "Employed" or p[-1] == "In Armed Forces"))
            lf = pick(le, lambda p, sex=sex: len(p) == 4 and p[1] == sex and p[-1] == "In labor force")
            prime_pop = pick(le, lambda p, sex=sex: len(p) == 3 and p[1] == sex and p[2] in PRIME)
            prime_emp = pick(le, lambda p, sex=sex: len(p) >= 4 and p[1] == sex and p[2] in PRIME and p[-1] in ("Employed", "In Armed Forces"))
            pop25 = pick(lb, lambda p, sex=sex: p[-1] == sex and len(p) == 2)
            ba = pick(lb, lambda p, sex=sex: len(p) == 3 and p[1] == sex and p[2] in BA)
            if not (len(pop16) == 1 and len(ages) >= 10 and emp and lf and len(prime_pop) == 4 and prime_emp and len(pop25) == 1 and len(ba) == 4):
                raise SystemExit(f"{y} {sex}: unexpected labels pop16={pop16} ages={len(ages)} emp={len(emp)} lf={len(lf)} prime={prime_pop} ba={ba}")
            e[f"{s}_pop16"] = e[pop16[0]]
            e[f"{s}_emp16"] = 100 * e[emp].sum(axis=1) / e[pop16[0]]
            e[f"{s}_lfpr16"] = 100 * e[lf].sum(axis=1) / e[pop16[0]]
            e[f"{s}_emp2554"] = 100 * e[prime_emp].sum(axis=1) / e[prime_pop].sum(axis=1)
            b[f"{s}_pop25"] = b[pop25[0]]
            b[f"{s}_ba25"] = 100 * b[ba].sum(axis=1) / b[pop25[0]]
        keep_e = ["f_emp16", "m_emp16", "f_lfpr16", "m_lfpr16", "f_emp2554", "m_emp2554", "f_pop16"]
        t = e[keep_e].join(b[["f_ba25", "m_ba25", "f_pop25"]]).reset_index()
        t = t[t["state"].isin(FIPS) & t["congressional district"].str.fullmatch(r"\d\d") & (t["congressional district"] != "98")]
        t["state"] = t["state"].map(FIPS)
        t["district"] = t["congressional district"].astype(int)
        t["key"] = t["state"] + "-" + t["district"].astype(str)
        t["congress"], t["acs_year"] = congress, y
        out.append(t.drop(columns=["congressional district"]))
        print(congress, y, "districts", len(t), "| women employed per 100 (median)", round(t.f_emp16.median(), 1),
              "| women BA+ per 100 (median)", round(t.f_ba25.median(), 1), flush=True)
    res = pd.concat(out, ignore_index=True)
    cols = ["congress", "acs_year", "state", "district", "key", "f_emp16", "m_emp16", "f_lfpr16", "m_lfpr16", "f_emp2554", "m_emp2554",
            "f_ba25", "m_ba25", "f_pop16", "f_pop25"]
    res = res[cols].sort_values(["congress", "state", "district"])
    for c in cols[5:13]:
        res[c] = res[c].round(2)
    res.to_csv(OUT, index=False, encoding="utf-8")
    print("rows", len(res))


if __name__ == "__main__":
    main()
