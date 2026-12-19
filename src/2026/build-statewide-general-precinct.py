#!/usr/bin/env python3
"""Build a statewide 2026-11-03 Kansas general election precinct results CSV
from the Secretary of State precinct-level xlsx exports in
~/code/openelections-sources-ks/2026/general.

Each xlsx has one long-format statewide sheet covering 101 counties (the
long sheet excludes Johnson/Sedgwick/Shawnee/Wyandotte) plus one
wide-format sheet per one of those four counties. This script transposes
the wide sheets, maps every wide column to a canonical (office, district,
candidate, party) borrowed from the statewide sheet, and writes one
combined CSV in the repo's standard layout:

    county,precinct,office,district,candidate,party,votes,vtd

The 2026 general wide sheets differ from the primary ones this was adapted
from:
- The wide sheets carry two leading id columns (PRECINCT CODE and PRECINCT
  NAME); output uses the name except where a sheet omits it (the SOS
  file's Wyandotte sheet), where the numeric code is used and then joined
  to the names the other Wyandotte sheets publish for the same codes.
- Candidate cells can carry a party prefix (DEM/REP/LIB/UKP/UKS), or a
  sheet can carry a party-marker row (Johnson's US House sheet marks all
  its columns NON) with the candidates on the next row. Unknown parties
  come from the statewide-sheet registry, which plain-named cells
  (Johnson, Wyandotte) also rely on.
- Race titles vary ("US Rep 3", "For United States Representative 2nd
  District", "Governor and Lt. Governor", ...); Sedgwick's US House sheet
  is titled without a district and its district comes from the candidate
  registry instead.
"""
import csv
import glob
import os
import re
import sys
from collections import defaultdict

import openpyxl

SRC_DIR = os.path.expanduser("~/code/openelections-sources-ks/2026/general")
ELECTION = "20261103"
REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
OUT_PATH = os.path.join(REPO, "2026", f"{ELECTION}__ks__general__precinct.csv")
WIDE_COUNTIES = {"Johnson": "JOHNSON", "Sedgwick": "SEDGWICK",
                 "Shawnee": "SHAWNEE", "Wyandotte": "WYANDOTTE"}
PARTY_PREFIX = {"DEM": "Democratic", "REP": "Republican",
                "LIB": "Libertarian", "UKP": "United Kansas",
                "UKS": "United Kansas"}

warnings = []


def norm_tokens(name):
    toks = re.findall(r"[a-zA-Z0-9]+", name.lower())
    return frozenset(t for t in toks if t not in ("jr", "sr", "ii", "iii"))


def parse_main_race(race):
    m = re.match(r"^United States House of Representatives (\d+)$", race)
    if m:
        return ("U.S. House", m.group(1))
    if race == "United States Senate":
        return ("U.S. Senate", "")
    if race == "Governor / Lt. Governor":
        return ("Governor", "")
    if race in ("Attorney General", "Secretary of State", "State Treasurer",
                "Commissioner of Insurance"):
        return (race, "")
    raise ValueError(f"unhandled race: {race!r}")


def parse_wide_title(title):
    """Wide-sheet column title -> (office, district or "")."""
    t = re.sub(r"^\s*For\s+", "", title.strip(), flags=re.I).lower()
    u = re.sub(r"\s+", " ", t)

    if "governor" in u:
        return ("Governor", "")
    if "secretary of state" in u:
        return ("Secretary of State", "")
    if "treasurer" in u:
        return ("State Treasurer", "")
    if "attorney general" in u:
        return ("Attorney General", "")
    if "insurance" in u:
        return ("Commissioner of Insurance", "")
    if "representative" in u or re.search(r"\bus rep", u) or \
            re.search(r"\bus house\b", u):
        m = re.search(r"(?:us rep|representative)\s*(\d+)", u)
        if m is None:
            m = re.search(r"district\s*(\d+)", u)
        if m:
            return ("U.S. House", m.group(1))
        # "United States Representative" with no district: the registry
        # supplies it (only Sedgwick's 2026 sheet does this).
        return ("U.S. House", "")
    if "senate" in u or "senator" in u:
        return ("U.S. Senate", "")
    raise ValueError(f"unhandled wide-sheet title: {title!r}")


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


def split_party(cell):
    """Candidate cell -> (name, party or None); strips a DEM/REP/... prefix."""
    m = re.match(r"^\s*(DEM|REP|LIB|UKP|UKS)\s+(.+)$", cell, flags=re.I)
    if m:
        return m.group(2).strip(), PARTY_PREFIX[m.group(1).upper()]
    return cell.strip(), None


def read_main(sheet, base):
    """Parse the long-format statewide sheet."""
    header = next(sheet.iter_rows(values_only=True))
    assert header[:7] == ("County", "Precinct", "Race", "Candidate",
                          "Party", "Votes", "VTD"), header
    rows, registry, counties = [], defaultdict(list), set()
    for r in sheet.iter_rows(min_row=2, values_only=True):
        if r[0] is None:
            continue
        county, precinct, race, cand, party, votes, vtd = r[:7]
        county = str(county).upper()
        if county in WIDE_COUNTIES.values():
            warnings.append(f"{base}: statewide sheet contains {county} rows")
        office, dist = parse_main_race(str(race))
        if cand not in registry[(office, dist, party)]:
            registry[(office, dist, party)].append(cand)
        counties.add(county)
        v = as_int(votes)
        if v is None:
            sys.exit(f"{base}: {county}/{precinct} redacted in statewide "
                     "sheet (unexpected)")
        rows.append([county, norm_precinct(precinct), office, dist, cand,
                     party, v, "" if vtd is None else str(vtd).strip()])
    return rows, registry, counties


def match_candidate(cand_name, office, dist, party, registry):
    """Map a wide-sheet candidate name to the canonical statewide-sheet name.

    district "": unknown. The registry may supply the district only when
    the whole office has been parsed to a single district (Sedgwick's
    US House sheet), never when the sheet names two of them (Wyandotte's,
    where "US Rep 3" is explicit).
    """
    toks = norm_tokens(cand_name)
    keys = [k for k in registry if k[0] == office and (dist == "" or k[1] == dist)]
    matches = [(name, key) for key in keys for name in registry[key]
               if toks == norm_tokens(name) or toks < norm_tokens(name)]
    if len(matches) > 1:
        exact = [m for m in matches if toks == norm_tokens(m[0])]
        if len(exact) == 1:
            matches = exact
    if len(matches) > 1:
        raise ValueError(f"ambiguous match for {cand_name!r} in {office} "
                         f"dist={dist!r}: {[m[0] for m in matches]}")
    if len(matches) == 1:
        name, key = matches[0]
        if party not in (None, "", key[2]):
            raise ValueError(f"party mismatch for {cand_name!r} in {office} "
                             f"dist={dist!r}: wide {party} vs statewide "
                             f"{key[2]}")
        return name, key[1], key[2], True
    return cand_name, "", (party or ""), False


def read_wide(sheet, county_name, registry, wyandotte_names):
    """Parse one wide-format county sheet; returns (rows, report)."""
    raw = [r for r in sheet.iter_rows(values_only=True)
           if not all(v is None for v in r)]
    if len(raw) < 4:
        raise ValueError(f"{county_name}: sheet unexpectedly short")

    title_row = raw[0]
    n_lead = 0
    for v in title_row:
        if isinstance(v, str) and v.strip().upper().startswith("PRECINCT"):
            n_lead += 1
        else:
            break
    if n_lead not in (1, 2):
        raise ValueError(f"{county_name}: unexpected leading columns "
                         f"{title_row[:n_lead + 1]!r}")
    has_names = n_lead == 2

    # Row 2 carries either the candidate names or a party-marker row
    # (DEM/REP/LIB/.../NON) with the names on row 3 (Johnson's US House
    # sheet).
    markers = ["" if v is None else str(v).strip().upper() for v in raw[1]]
    tail = [v for v in markers[n_lead:] if v != ""]
    if tail and set(tail) <= set(PARTY_PREFIX) | {"NON"}:
        candidates = ["" if v is None else str(v).strip() for v in raw[2]]
        data_start = 3
    else:
        markers = None
        candidates = ["" if v is None else str(v).strip() for v in raw[1]]
        data_start = 2

    cols = []
    for c in range(n_lead, len(title_row)):
        title = title_row[c]
        if title is None:
            # Trailing style columns (Shawnee's State Treasurer and US
            # Senate sheets): skip only if the column carries no data.
            if not any(c < len(r) and r[c] is not None for r in raw[1:]):
                continue
            raise ValueError(f"{county_name} col {c}: no title")
        office, dist = parse_wide_title(str(title))
        cell = candidates[c] if c < len(candidates) else ""
        if not cell:
            raise ValueError(f"{county_name} col {c} ({title}): no candidate")
        if markers:
            marker = markers[c]
            party = None if marker == "NON" else PARTY_PREFIX[marker]
            cand_name = cell
        else:
            cand_name, party = split_party(cell)
        canonical, dist, party, ok = match_candidate(cand_name, office, dist,
                                                     party, registry)
        if not ok:
            warnings.append(f"{county_name} [{title}]: {cand_name!r} not "
                            "found in statewide sheet; name kept as-is")
        cols.append((office, dist, party, canonical, c))

    # Body rows are those between the candidate rows and the trailing
    # COUNTY TOTALS row, whose code cell is None or literally 'ZZZ'.
    body = raw[data_start:]
    totals = None
    for i, r in enumerate(reversed(body)):
        lead = str(r[0]).strip().upper() if r[0] is not None else ""
        lead_label = str(r[n_lead - 1]).strip().upper() \
            if n_lead > 1 and len(r) > n_lead - 1 else ""
        if lead == "ZZZ" or (r[0] is None and
                             any(lead_label == "COUNTY TOTALS" or
                                 str(v).strip().upper() == "COUNTY TOTALS"
                                 for v in r[1:n_lead])):
            totals = r
            body = body[:len(body) - i - 1]
            break
    if totals is None:
        sys.exit(f"{county_name}: no COUNTY TOTALS row found")
    if has_names:
        if str(totals[n_lead - 1]).strip().upper() != "COUNTY TOTALS":
            sys.exit(f"{county_name}: trailing totals row {totals[:2]!r} "
                     "is not labeled COUNTY TOTALS")

    # Locate the precinct id: the name column where the sheet has one,
    # the code column where it does not. The SOS file's Wyandotte sheet
    # omits the name column; its numeric codes are joined to the names
    # the other Wyandotte sheets publish for the same codes.
    ids = []
    for r in body:
        if has_names:
            ids.append(str(r[1]).strip())
        elif county_name == "WYANDOTTE":
            code = norm_precinct(r[0])
            if code in wyandotte_names:
                ids.append(wyandotte_names[code])
            else:
                warnings.append(f"WYANDOTTE: code {code!r} has no name in "
                                "other sheets; code kept")
                ids.append(code)
        else:
            ids.append(norm_precinct(r[0]))

    out, report = [], []
    for r, pid in zip(body, ids):
        if str(r[0]).strip().upper() == "ZZZ":
            continue
        for office, dist, party, canonical, c in cols:
            v = as_int(r[c]) if c < len(r) else 0
            out.append([county_name, pid, office, dist, canonical, party,
                        "" if v is None else v, ""])

    # Validate: sum of precinct rows per column == COUNTY TOTALS value.
    # Redacted (KSA 25-2701(a)(2)) cells are unknown, so the precinct sum
    # may legitimately fall short of the county total; report that gap.
    sums, redacts = {}, {}
    for r, _ in zip(body, ids):
        for office, dist, party, _, c in cols:
            v = as_int(r[c]) if c < len(r) else 0
            if v is None:
                redacts[c] = redacts.get(c, 0) + 1
            else:
                sums[c] = sums.get(c, 0) + v
    for office, dist, party, _, c in cols:
        expect = as_int(totals[c]) if c < len(totals) else 0
        label = f"{office}" + (f" {dist}" if dist else "")
        if sums[c] > expect:
            report.append(f"{county_name} col {c + 1} ({label}): precinct "
                          f"sums {sums[c]} EXCEEDS COUNTY TOTALS {expect}")
        elif sums[c] != expect:
            report.append(f"{county_name} col {c + 1} ({label}): precinct "
                          f"sums {sums[c]} short of COUNTY TOTALS {expect} "
                          f"by {expect - sums[c]}" +
                          (f" ({redacts.get(c, 0)} redacted cell(s))"
                           if redacts.get(c, 0)
                           else " (NO redactions!)"))
    return out, report


def build_wyandotte_names(files):
    """{code -> name} for Wyandotte, from the sheets that publish names."""
    names = {}
    for f in files:
        base = os.path.basename(f)
        wb = openpyxl.load_workbook(f, read_only=True)
        sheet = wb["WYANDOTTE"]
        raw = [r for r in sheet.iter_rows(values_only=True)
               if not all(v is None for v in r)]
        head = [str(v).strip().upper() for v in raw[0] if v is not None]
        if "PRECINCT NAME" not in head:
            wb.close()
            continue
        for r in raw[2:]:
            code, name = r[0], r[1]
            if code is None or name is None:
                continue
            code, name = norm_precinct(code), norm_precinct(name)
            if str(code).strip().upper() in ("ZZZ",) or \
                    str(name).strip().upper() == "COUNTY TOTALS":
                continue
            if code in names and names[code] != name:
                sys.exit(f"{base}: Wyandotte code {code} maps to both "
                         f"{names[code]!r} and {name!r}")
            names[code] = name
        wb.close()
    return names


def main():
    files = sorted(glob.glob(os.path.join(SRC_DIR, "*.xlsx")))
    if not files:
        sys.exit(f"no xlsx files found in {SRC_DIR}")

    all_rows, per_file = [], []
    wyandotte_names = build_wyandotte_names(files)

    for f in files:
        base = os.path.basename(f)
        wb = openpyxl.load_workbook(f, read_only=True)
        main_rows, registry, main_counties = read_main(
            wb[wb.sheetnames[0]], base)

        overlap = {WIDE_COUNTIES[s.title()]
                   for s in wb.sheetnames[1:]} & main_counties
        if overlap:
            sys.exit(f"{base}: {overlap} present in both statewide and wide")

        n_main, n_wide = len(main_rows), 0
        all_rows.extend(main_rows)
        for s in wb.sheetnames[1:]:
            county = WIDE_COUNTIES.get(s.title())
            if county is None:
                sys.exit(f"{base}: unknown sheet {s!r}")
            rows, report = read_wide(wb[s], county, registry, wyandotte_names)
            warnings.extend(f"{base}: {m}" for m in report)
            all_rows.extend(rows)
            n_wide += len(rows)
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
    seen = set()
    for r in rows_out:
        k = (r[0], r[1], r[2], r[3], r[4], r[5], r[6])
        if k in seen:
            sys.exit(f"duplicate output row: {k}")
        seen.add(k)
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

    print(f"wrote {OUT_PATH}: {len(rows_out)} rows, "
          f"{len(counties_out)} counties")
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
