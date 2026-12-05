#!/usr/bin/env python3
"""Build a statewide 2026-08-04 Kansas primary precinct results CSV from
the Secretary of State precinct-level xlsx exports in
~/code/openelections-sources-ks/2026.

Each xlsx has one long-format statewide sheet (which excludes
Johnson/Sedgwick/Shawnee/Wyandotte) plus one wide-format sheet per one
of those four counties. This script transposes the wide sheets, maps
every wide column to a canonical (office, district, candidate, party)
borrowed from the statewide sheet, and writes one combined CSV in the
repo's standard layout:

    county,precinct,office,district,candidate,party,votes,vtd
"""
import csv
import glob
import os
import re
import sys
from collections import defaultdict

import openpyxl

SRC_DIR = os.path.expanduser("~/code/openelections-sources-ks/2026")
REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
OUT_PATH = os.path.join(REPO, "2026", "20260804__ks__primary__precinct.csv")
WIDE_COUNTIES = {"Johnson": "JOHNSON", "Sedgwick": "SEDGWICK",
                 "Shawnee": "SHAWNEE", "Wyandotte": "WYANDOTTE"}

warnings = []


def norm_tokens(name):
    toks = re.findall(r"[a-zA-Z0-9]+", name.lower())
    return frozenset(t for t in toks if t not in ("jr", "sr", "ii", "iii"))


def parse_main_race(race):
    m = re.match(r"^District (Court|Magistrate) Judge ([\d-]+(?: \(Unexp\))?)$",
                 race)
    if m:
        office = ("District Court Judge" if m.group(1) == "Court"
                  else "District Magistrate Judge")
        return (office, m.group(2))
    m = re.match(r"^Member, State Board of Education (\d+)$", race)
    if m:
        return ("State Board of Education", m.group(1))
    m = re.match(r"^Kansas House of Representatives (\d+)$", race)
    if m:
        return ("State House", m.group(1))
    m = re.match(r"^Kansas Senate (\d+)$", race)
    if m:
        return ("State Senate", m.group(1))
    m = re.match(r"^United States House of Representatives (\d+)$", race)
    if m:
        return ("U.S. House", m.group(1))
    if race == "United States Senate":
        return ("U.S. Senate", "")
    if race == "Governor / Lt. Governor":
        return ("Governor", "")
    if race in ("Attorney General", "Secretary of State", "State Treasurer",
                "Commissioner of Insurance", "Constitutional Amendment"):
        return (race, "")
    raise ValueError(f"unhandled race: {race!r}")


def _num(u, pattern):
    m = re.search(pattern, u)
    return m.group(1) if m else None


def parse_title(title):
    """Wide-sheet column title -> (office, district, party_hint)."""
    t = title.strip()
    party_hint = None
    m = re.match(r"^(DEM|REP|NON)\b\s*(.*)$", t)
    if m:
        party_hint = None if m.group(1) == "NON" else m.group(1)
        t = m.group(2)
    unexp = " (Unexp)" if "unexp" in t.lower() else ""
    u = re.sub(r"\bfor\b", " ", t.lower())
    u = u.replace("contitutional", "constitutional")

    if "magistrate" in u:
        d = _num(u, r"(?:district|dist)\s*(\d+)")
        d2 = _num(u, r"(?:pos|division|div)\s*(\d+)")
        if d and d2:
            return ("District Magistrate Judge", f"{d}-{d2}{unexp}", party_hint)
    if "court judge" in u:
        # 'District 18 Div 4' vs '29th District 10th Division'
        d = _num(u, r"(?:district|dist)\s*(\d+)\s*(?:div|division)")
        if d is None:
            d = _num(u, r"(\d+)(?:st|nd|rd|th)?\s+district")
        if d is None:
            d = _num(u, r"(?:district|dist)\s*(\d+)")
        d2 = _num(u, r"(?:div|division)\s*(\d+)")
        if d2 is None:
            d2 = _num(u, r"(\d+)(?:st|nd|rd|th)?\s*(?:div|division)")
        if d is None:
            d = _num(u, r"(\d+)(?:st|nd|rd|th)? district")
        if d:
            dist = f"{d}-{d2}" if d2 else d
            return ("District Court Judge", f"{dist}{unexp}", party_hint)
    if "governor" in u:
        return ("Governor", "", party_hint)
    if "attorney general" in u:
        return ("Attorney General", "", party_hint)
    if "insurance" in u:
        return ("Commissioner of Insurance", "", party_hint)
    if "secretary of state" in u:
        return ("Secretary of State", "", party_hint)
    if "treasurer" in u:
        return ("State Treasurer", "", party_hint)
    if "board of education" in u:
        d = _num(u, r"(\d+)(?:st|nd|rd|th)?")
        return ("State Board of Education", d or "", party_hint)
    if "amendment" in u:
        return ("Constitutional Amendment", "", party_hint)
    if "state representative" in u or "kansas representative" in u:
        d = _num(u, r"(\d+)(?:st|nd|rd|th)?")
        return ("State House", d or "", party_hint)
    if "state senate" in u:
        d = _num(u, r"(\d+)(?:st|nd|rd|th)?")
        return ("State Senate", (d or "") + unexp, party_hint)
    if "us rep" in u or "representative" in u:
        d = _num(u, r"(?:us rep|representative)\s*(\d+)")
        if d is None:
            d = _num(u, r"(\d+)(?:st|nd|rd|th)?")
        return ("U.S. House", d or "", party_hint)
    if "senate" in u or "senator" in u:
        return ("U.S. Senate", "", party_hint)
    raise ValueError(f"unhandled wide-sheet title: {title!r}")


def firstlast_to_lastfirst(name):
    """'Rodger L. Woods Jr' -> 'Woods Jr, Rodger L.'"""
    toks = name.split()
    suffix = {"Jr", "Jr.", "Sr", "Sr.", "II", "III"}
    if len(toks) > 2 and toks[-1] in suffix:
        return f"{toks[-2]} {toks[-1]}, {' '.join(toks[:-2])}"
    if len(toks) < 2:
        return name
    return f"{toks[-1]}, {' '.join(toks[:-1])}"


def as_int(v):
    """Vote cell -> int; redacted cells (KSA 25-2701(a)(2)) -> None."""
    if v is None:
        return 0
    if isinstance(v, str):
        v = v.strip()
        if v == "":
            return 0
        if "redact" in v.lower():
            return None
        return int(float(v))
    return int(v)


def norm_precinct(p):
    s = " ".join(str(p).split())
    if s.isdigit() and str(int(s)) != s:
        return str(int(s))
    return s


def read_main(sheet):
    """Parse the long-format statewide sheet."""
    header = next(sheet.iter_rows(values_only=True))
    assert header[:7] == ("County", "Precinct", "Race", "Candidate",
                          "Party", "Votes", "VTD"), header
    rows, registry, reg_tokens, counties = [], defaultdict(list), defaultdict(list), set()
    for r in sheet.iter_rows(min_row=2, values_only=True):
        if r[0] is None:
            continue
        county, precinct, race, cand, party, votes, vtd = r[:7]
        county = str(county).upper()
        if county in WIDE_COUNTIES.values():
            warnings.append(f"statewide sheet contains {county} rows")
        office, dist = parse_main_race(str(race))
        key = (office, dist, party)
        if cand not in registry[key]:
            registry[key].append(cand)
            reg_tokens[key].append(norm_tokens(cand))
        counties.add(county)
        rows.append([county, norm_precinct(precinct), office, dist, cand,
                     party, as_int(votes) if as_int(votes) is not None
                     else sys.exit(f"{county}/{precinct} redacted in "
                                   "statewide sheet (unexpected)"),
                     "" if vtd is None else str(vtd).strip()])
    return rows, registry, reg_tokens, counties


def match_candidate(cand_name, office, dist, party, registry):
    """Map a wide-sheet candidate name to the canonical statewide-sheet name."""
    key = (office, dist, party)
    toks = norm_tokens(cand_name)
    matches = [name for name in registry.get(key, [])
               if toks == norm_tokens(name) or toks < norm_tokens(name)]
    if len(matches) == 1:
        return matches[0], True
    if len(matches) > 1:
        # Try to break a tie on exact token-set equality.
        exact = [name for name in matches if toks == norm_tokens(name)]
        if len(exact) == 1:
            return exact[0], True
        raise ValueError(f"ambiguous match for {cand_name!r} in {key}: {matches}")
    return None, False


def read_wide(sheet, county_name, registry, canonical_amend):
    """Parse one wide-format county sheet; returns list of output rows."""
    raw = [r for r in sheet.iter_rows(values_only=True)
           if not all(v is None for v in r)]
    if len(raw) < 4:
        raise ValueError(f"{county_name}: sheet unexpectedly short")
    # All per-column rows align with title_row: index 0 is the precinct
    # column, column c lives at index c.
    title_row = raw[0]
    row2 = [("" if v is None else str(v).strip()) for v in raw[1]]
    if set(row2[1:]) <= {"DEM", "REP", "NON", ""} and any(row2[1:]):
        party_vals, cand_vals, data_start = row2, [
            "" if v is None else str(v).strip() for v in raw[2]], 3
    else:
        party_vals, cand_vals, data_start = None, [
            "" if v is None else str(v).strip() for v in raw[1]], 2

    n = len(title_row) - 1
    cols = []
    for c in range(1, n + 1):
        title = title_row[c]
        if title is None:
            raise ValueError(f"{county_name} col {c}: no title")
        office, dist, party_hint = parse_title(str(title))
        party = ""
        if party_vals is not None and party_vals[c] in ("DEM", "REP"):
            party = "Democratic" if party_vals[c] == "DEM" else "Republican"
        elif party_hint in ("DEM", "REP"):
            party = "Democratic" if party_hint == "DEM" else "Republican"
        cand_name = cand_vals[c] if c < len(cand_vals) else ""
        if not cand_name:
            raise ValueError(f"{county_name} col {c} ({title}): no candidate")

        if office == "Constitutional Amendment":
            yn = cand_name.strip().lower()
            if yn not in ("yes", "no"):
                raise ValueError(f"{county_name} col {c}: unexpected amendment "
                                 f"candidate {cand_name!r}")
            canonical = canonical_amend[yn]
            party = ""
        else:
            canonical, ok = match_candidate(cand_name, office, dist, party,
                                            registry)
            if not ok:
                warnings.append(f"{county_name} [{title}]: {cand_name!r} not "
                                "found in statewide sheet; name kept as-is")
                canonical = firstlast_to_lastfirst(cand_name)
        cols.append((title, office, dist, party, canonical))

    # Locate the trailing COUNTY TOTALS row (used for validation only).
    totals = None
    body = raw[data_start:]
    if str(body[-1][0]).strip().upper() == "COUNTY TOTALS":
        totals = body[-1]
        body = body[:-1]

    out = []
    for r in body:
        if r[0] is None:
            continue
        pname = str(r[0]).strip()
        if pname.upper() == "COUNTY TOTALS":
            continue
        for c in range(1, n + 1):
            title, office, dist, party, canonical = cols[c - 1]
            v = as_int(r[c]) if c < len(r) else 0
            out.append([county_name, norm_precinct(r[0]), office, dist,
                        canonical, party, "" if v is None else v, ""])

    # Validate: sum of precinct rows per column == COUNTY TOTALS value.
    # Redacted (KSA 25-2701(a)(2)) cells are unknown, so the precinct sum
    # may legitimately fall short of the county total; report that gap.
    report = []
    if totals is not None:
        sums = [0] * n
        redacts = [0] * n
        for r in body:
            if r[0] is None:
                continue
            for c in range(1, n + 1):
                v = as_int(r[c]) if c < len(r) else 0
                if v is None:
                    redacts[c - 1] += 1
                else:
                    sums[c - 1] += v
        for c in range(n):
            expect = as_int(totals[c + 1])
            if sums[c] > expect:
                report.append(f"{county_name} col {c+1} ({cols[c][0]}): "
                              f"precinct sums {sums[c]} EXCEEDS COUNTY TOTALS "
                              f"{expect}")
            elif sums[c] != expect:
                report.append(f"{county_name} col {c+1} ({cols[c][0]}): "
                              f"precinct sums {sums[c]} short of COUNTY TOTALS "
                              f"{expect} by {expect - sums[c]}" +
                              (f" ({redacts[c]} redacted cell(s))"
                               if redacts[c] else " (NO redactions!)"))
    else:
        report.append(f"{county_name}: no COUNTY TOTALS row found")
    return out, report


def main():
    files = sorted(glob.glob(os.path.join(SRC_DIR, "*.xlsx")))
    if not files:
        sys.exit(f"no xlsx files found in {SRC_DIR}")

    all_rows, counts, per_file = [], defaultdict(int), []
    for f in files:
        base = os.path.basename(f)
        wb = openpyxl.load_workbook(f, read_only=True)
        main_rows, registry, reg_tokens, main_counties = read_main(
            wb[wb.sheetnames[0]])

        canonical_amend = {}
        for (office, dist, party), names in registry.items():
            if office == "Constitutional Amendment":
                for name in names:
                    if '"YES"' in name:
                        canonical_amend["yes"] = name
                    elif '"NO"' in name:
                        canonical_amend["no"] = name
        if "Constitutional Amendment" in [o for o, d, p in registry]:
            missing = {"yes", "no"} - set(canonical_amend)
            if missing:
                sys.exit(f"{base}: missing amendment names {missing} in "
                         "statewide sheet")

        overlap = {WIDE_COUNTIES[s.title()] for s in wb.sheetnames[1:]} & main_counties
        if overlap:
            sys.exit(f"{base}: {overlap} present in both statewide and wide")

        n_main = len(main_rows)
        n_wide = 0
        for s in wb.sheetnames[1:]:
            county = WIDE_COUNTIES.get(s.title())
            if county is None:
                sys.exit(f"{base}: unknown sheet {s!r}")
            rows, report = read_wide(wb[s], county, registry, canonical_amend)
            warnings.extend(f"{base}: {m}" for m in report)
            counts[(county, "TOTALSROW")] += 1
            all_rows.extend(rows)
            n_wide += len(rows)
        all_rows.extend(main_rows)
        per_file.append((base, n_main, n_wide))
        wb.close()

    # Sort: county, precinct, then keep source order within a precinct.
    keyed = sorted(
        enumerate(all_rows),
        key=lambda t: (t[1][0].lower(),
                       re.sub(r"[^a-z0-9]", "", t[1][1].lower()),
                       t[0]))
    rows_out = [r for _, r in keyed]

    # Sanity checks.
    seen = {}
    for r in rows_out:
        k = (r[0], r[1], r[2], r[3], r[4], r[5], r[6])
        if k in seen:
            sys.exit(f"duplicate output row: {k}")
        seen[k] = True
    counties_out = sorted({r[0] for r in rows_out})
    if len(counties_out) != 105:
        warnings.append(f"only {len(counties_out)} counties in output: "
                        f"{counties_out}")

    os.makedirs(os.path.dirname(OUT_PATH), exist_ok=True)
    with open(OUT_PATH, "w", newline="") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(["county", "precinct", "office", "district", "candidate",
                    "party", "votes", "vtd"])
        for r in rows_out:
            w.writerow(r)

    print(f"wrote {OUT_PATH}: {len(rows_out)} rows, {len(counties_out)} counties")
    for base, n_main, n_wide in per_file:
        print(f"  {base}: {n_main} statewide rows, {n_wide} wide-sheet rows")
    # Statewide candidate totals for eyeballing against certified results.
    tallies, blanks = defaultdict(int), defaultdict(int)
    for r in rows_out:
        if r[6] == "":
            blanks[(r[2], r[3], r[4], r[5])] += 1
            continue
        tallies[(r[2], r[3], r[4], r[5])] += r[6]
    print("\nstatewide votes by office/district/candidate:")
    cur = None
    for k in sorted(tallies, key=lambda k: (k[0], k[1], k[2], k[3])):
        if k[:2] != cur:
            cur = k[:2]
            print(f"  {k[0]}" + (f" {k[1]}" if k[1] else ""))
        extra = f"  [{blanks[k]} redacted precincts]" if k in blanks else ""
        print(f"    {k[2]:55s} {k[3]:12s} {tallies[k]:>8d}{extra}")
    if warnings:
        print("\nwarnings:")
        for w in warnings:
            print("  -", w)


if __name__ == "__main__":
    main()
