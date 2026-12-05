#!/usr/bin/env python3
"""Build statewide 2022 Kansas precinct results CSVs (2022-08-02 primary
and 2022-11-08 general) from the Secretary of State office-level xlsx
exports in ~/code/openelections-sources-ks/2022/{primary,general}.

The layout is a hybrid of the 2024 and 2026 exports: long-format
statewide sheets excluding Johnson/Sedgwick/Shawnee/Wyandotte plus
wide-format sheets for those counties, with 2/3-row headers, party
embedded in candidate names or titles, merged title cells, write-in
columns, and Yes/No retention pairs. 2022-specific handling:

- Johnson's general sheets add a VTD column after PRECINCT NAME, and
  an all-None spacer column before the first vote column; both are
  handled by the leading-column scan.
- The general Supreme Court file holds retention races: Wyandotte
  titles give only 'Justice Position N' (the judge name comes from the
  statewide sheet), while Johnson gives 'Supreme Court - Surname'.
- Shawnee's Supreme Court sheet has REGISTERED VOTERS/BALLOTS CAST
  meta columns, treated as leading columns.
- The general Constitutional Amendment questions (Q1 Rules and
  Regulations, Q2 Sheriff Election and Recall) keep the statewide
  sheet's race names as the office, and the wide sheets'
  'Constitutional Amendment N' titles map by question number.
- The Shawnee retention judges, amendment questions, etc. carry only
  Yes/No in the candidate row; the judge name comes from the title.
- The general US-House/Senate and other district-less wide titles
  adopt the district (and party) from the statewide-sheet registry.

The Turnout-Information xlsx is not results and is skipped. The
primary is processed first so its registry (candidates in 'Last,
First' form) can supply party/district info the general wide sheets
omit.

Output: one CSV per election in the repo's standard layout
    county,precinct,office,district,candidate,party,votes,vtd
"""
import csv
import glob
import os
import re
import sys
from collections import defaultdict

import openpyxl

SRC = os.path.expanduser("~/code/openelections-sources-ks/2022")
REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
WIDE_COUNTIES = {"JOHNSON": "JOHNSON", "SEDGWICK": "SEDGWICK",
                 "SHAWNEE": "SHAWNEE", "WYANDOTTE": "WYANDOTTE"}
# Sedgwick's judge/DA wide-sheet titles omit the judicial district
# number (18th judicial district, Sedgwick County).
COUNTY_DISTRICT = {"SEDGWICK": "18"}
PARTY_TOKENS = {"dem": "Democratic", "rep": "Republican",
                "lib": "Libertarian", "ind": "independent",
                "lind": "independent"}
PARTY_ROW_SET = set(PARTY_TOKENS) | {"non"}
ELECTIONS = {
    "primary": ("primary", "20220802__ks__primary__precinct.csv"),
    "general": ("general", "20221108__ks__general__precinct.csv"),
}

warnings = []
# Per-file Constitutional Amendment context: question number (from the
# filename) and the race name from the statewide sheet (the office).
FILE_AMENDMENT = {"num": None, "office": None}


def norm_tokens(name):
    toks = re.findall(r"[a-zA-Z0-9]+", str(name).lower())
    stop = {"jr", "sr", "ii", "iii", "and", "for"}
    return frozenset(t for t in toks if t not in stop)


def firstlast_to_lastfirst(name):
    toks = str(name).split()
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
    if isinstance(v, (int, float)):
        return int(v)
    v = str(v).strip()
    if v == "":
        return 0
    if "redact" in v.lower() or "ksa 25-2701" in v.lower():
        return None
    return int(float(v))


def norm_precinct(p):
    s = " ".join(str(p).split())
    if s.isdigit() and str(int(s)) != s:
        return str(int(s))
    return s


def strip_party(text):
    """("DEM Laura Kelly") -> (party or None, rest)."""
    text = str(text).strip()
    m = re.match(r"^(Democratic|Republican|LIB|DEM|REP|IND|ind|LIND|lind)"
                 r"(?:\s+(.*))?$", text)
    if not m:
        return None, text
    return PARTY_TOKENS.get(m.group(1).lower()), (m.group(2) or "").strip()


def _num(text, pattern):
    m = re.search(pattern, text)
    return m.group(1) if m else None


ORDN = r"(\d+)(?:st|nd|rd|th)?"


def parse_title(title):
    """Wide-sheet column title -> (office, district, judge/pos, party)."""
    t = str(title).strip()
    party_hint, rest = strip_party(t)
    low = re.sub(r"\bfor\b", " ", rest.lower())
    low = re.sub(r"\bks\b", " ", low)
    low = re.sub(r"\s+", " ", low)

    if "supreme court" in low:
        d = _num(low, r"pos\s*#?\s*(\d+)") or _num(low, r"position\s*(\d+)")
        name = (_num(rest, r"(?i)pos\s*#?\d+\s+(.+)$")
                or _num(rest, r"-\s*(.+)$"))
        return ("Supreme Court", d or "", name, party_hint)
    if "amendment" in low:
        num = _num(low, r"amendment\s*(?:question\s*)?(\d+)")
        return ("Constitutional Amendment", "", num, party_hint)
    if "magistrate" in low:
        d = _num(low, ORDN + r"\s+(?:judicial\s+)?dist\b") or \
            _num(low, r"district\s+(\d+)")
        d2 = _num(low, r"(?:pos|div(?:ision)?)\s*(\d+)")
        name = (_num(rest, r"(?i)(?:pos|div(?:ision)?)\s*\d+\s+(.+)$")
                or _num(rest, r"-\s*(.+)$"))
        dist = f"{d}-{d2}" if d and d2 else (d or "")
        return ("District Magistrate Judge", dist, name, party_hint)
    if "district attorney" in low:
        d = _num(low, r"district attorney\s+(\d+)") or \
            _num(low, ORDN + r"\s+(?:judicial\s+)?district")
        return ("District Attorney", d or "", None, party_hint)
    if "attorney general" in low:
        return ("Attorney General", "", None, party_hint)
    if "secretary of state" in low:
        return ("Secretary of State", "", None, party_hint)
    if "insurance" in low:
        return ("Commissioner of Insurance", "", None, party_hint)
    if "treasurer" in low:
        return ("State Treasurer", "", None, party_hint)
    if ("court judge" in low or "district court" in low
            or re.search(r"judicial dist", low)):
        d = _num(low, r"(?:district|dist)\s*(\d+)\s*(?:div|division)") or \
            _num(low, ORDN + r"\s+(?:judicial\s+)?dist\b") or \
            _num(low, ORDN + r"\s+district") or \
            _num(low, r"district\s+(\d+)")
        d2 = _num(low, r"(?:div|division)\s*(\d+)") or \
            _num(low, ORDN + r"\s*(?:div|division)")
        name = (_num(rest, r"(?i)(?:div|division)\s*\d+\s+(.+)$")
                or _num(rest, r"-\s*(.+)$"))
        dist = f"{d}-{d2}" if d and d2 else (d or "")
        return ("District Court Judge", dist, name, party_hint)
    if "president" in low:
        return ("President", "", None, party_hint)
    if "board of education" in low:
        return ("State Board of Education", _num(low, ORDN) or "", None,
                party_hint)
    if re.search(r"(?:state|kansas) senator", low) or re.search(r"state senate",
                                                                low):
        return ("State Senate", _num(low, ORDN) or "", None, party_hint)
    if re.search(r"united states? representative", low) or \
            re.search(r"\bus rep(?:resentative)?\b", low):
        return ("U.S. House", _num(low, ORDN) or "", None, party_hint)
    if "representative" in low:
        return ("State House", _num(low, ORDN) or "", None, party_hint)
    if "senate" in low or "senator" in low:
        return ("U.S. Senate", "", None, party_hint)
    if "governor" in low:
        return ("Governor", "", None, party_hint)
    raise ValueError(f"unhandled wide-sheet title: {title!r}")


def parse_main_race(race):
    m = re.match(r"^Supreme Court Justice (\d+)$", str(race))
    if m:
        return ("Supreme Court", m.group(1))
    m = re.match(r"^District (Court|Magistrate) Judge ([\d-]+(?: \(Unexp\))?)$",
                 str(race))
    if m:
        office = ("District Court Judge" if m.group(1) == "Court"
                  else "District Magistrate Judge")
        return (office, m.group(2))
    if race == "President / Vice President":
        return ("President", "")
    m = re.match(r"^District Attorney (\d+)$", str(race))
    if m:
        return ("District Attorney", m.group(1))
    m = re.match(r"^Member, State Board of Education (\d+)$", str(race))
    if m:
        return ("State Board of Education", m.group(1))
    m = re.match(r"^Kansas House of Representatives (\d+)$", str(race))
    if m:
        return ("State House", m.group(1))
    m = re.match(r"^Kansas Senate (\d+)$", str(race))
    if m:
        return ("State Senate", m.group(1))
    m = re.match(r"^United States House of Representatives (\d+)$", str(race))
    if m:
        return ("U.S. House", m.group(1))
    if str(race).startswith("Constitutional Amendment"):
        if FILE_AMENDMENT["office"] is None:
            FILE_AMENDMENT["office"] = race
        return (race, "")
    if race in ("Attorney General", "Secretary of State", "State Treasurer",
                "Commissioner of Insurance"):
        return (race, "")
    if race == "United States Senate":
        return ("U.S. Senate", "")
    if race == "Governor / Lt. Governor":
        return ("Governor", "")
    raise ValueError(f"unhandled race: {race!r}")


class Registry:
    """(office, district, party) -> canonical candidate names."""

    def __init__(self):
        self.data = {}

    def add(self, office, dist, party, canonical):
        key = (office, str(dist), party)
        names = self.data.setdefault(key, [])
        if canonical not in names:
            names.append(canonical)

    def match(self, office, dist, party, toks):
        """Candidate whose name tokens equal-or-contain `toks`.

        Party '' is a wildcard. An exact district beats any other
        district. Returns (name, key) or None; raises on ambiguity.
        """
        dist = str(dist)
        wanted = ([dist] if dist else
                  sorted(k[1] for k in self.data if k[0] == office))
        for want_d in wanted:
            for k, names in self.data.items():
                if k[0] != office or k[1] != want_d:
                    continue
                if party and k[2] != party:
                    continue
                if not toks:
                    continue  # refuse to match by empty token set
                hits = [n for n in names
                        if toks == norm_tokens(n) or toks < norm_tokens(n)]
                if len(hits) == 1:
                    return hits[0], k
                if len(hits) > 1:
                    exact = [n for n in hits if toks == norm_tokens(n)]
                    if len(exact) == 1:
                        return exact[0], k
                    raise ValueError(f"ambiguous name {toks} in {k}: {hits}")
        return None


REGISTRY = Registry()


def resolve_candidate(cand_name, office, dist, party):
    """-> (canonical, party, adopted_dist) — adopted_dist is None unless
    the title omitted the district and the registry supplied one."""
    toks = norm_tokens(cand_name)
    hit = REGISTRY.match(office, dist, party, toks)
    if hit is None and party:
        hit = REGISTRY.match(office, dist, "", toks)
    if hit is None and not dist:
        hit = REGISTRY.match(office, "", party, toks)
    if hit is not None:
        canonical, key = hit
        adopted = key[1] if not dist and key[1] else None
        return canonical, key[2], adopted
    canonical = firstlast_to_lastfirst(cand_name)
    REGISTRY.add(office, dist, party, canonical)
    warnings.append(f"{office} {dist} [{party or 'n/p'}]: {cand_name!r} not "
                    "found in statewide sheets; kept as-is")
    return canonical, party, None


def retention_candidate(office, dist, vote, target_name, county, title):
    """-> (canonical, dist). Vote-suffix lookup by district first,
    then by judge-name tokens across the office."""
    suffix = f'- "{vote}"'
    if str(dist):
        names = REGISTRY.data.get((office, str(dist), ""), [])
        hits = [n for n in names if n.endswith(suffix)]
        if len(hits) == 1:
            return hits[0], str(dist)
        if len(hits) > 1:
            raise ValueError(f"ambiguous {suffix} in {office}/{dist}: {hits}")
    toks = norm_tokens(target_name) if target_name else frozenset()
    hits, dists = [], []
    for (o, d, p), names in REGISTRY.data.items():
        if o != office or p != "":
            continue
        for n in names:
            if not n.endswith(suffix):
                continue
            if toks and not (toks == norm_tokens(n) or toks < norm_tokens(n)):
                continue
            hits.append(n)
            dists.append(d)
    if hits:
        uniq = {}
        for n, d in zip(hits, dists):
            uniq.setdefault(n, set()).add(d)
        if len(uniq) == 1:
            n = next(iter(uniq))
            district = next(iter(sorted(uniq[n])))
            return n, district
        raise ValueError(f"ambiguous {suffix} for {office} "
                         f"({target_name!r}): {uniq}")
    warnings.append(f"{county} [{title!r}]: retention '{suffix}' for "
                    f"{office}/{dist or 'no district'} ({target_name!r}) not "
                    "found; kept as-is")
    base = target_name if "," in str(target_name) else \
        firstlast_to_lastfirst(target_name)
    REGISTRY.add(office, dist, "", f"{base} - {suffix}")
    return f"{base} - {suffix}", str(dist) if dist else ""


def read_main(ws):
    header = next(ws.iter_rows(values_only=True))
    assert header[:7] == ("County", "Precinct", "Race", "Candidate",
                          "Party", "Votes", "VTD"), header
    rows = []
    for r in ws.iter_rows(min_row=2, values_only=True):
        if r[0] is None:
            continue
        county, precinct, race, cand, party, votes, vtd = r[:7]
        county = str(county).upper()
        if county in WIDE_COUNTIES:
            continue  # carried by that county's own wide sheet
        if str(precinct).strip() == "" or precinct is None:
            continue  # VTD-only rows without a precinct or results
        office, dist = parse_main_race(race)
        REGISTRY.add(office, dist, party, cand)
        votes = as_int(votes)
        if votes is None:
            sys.exit(f"{county}/{precinct}: redacted vote in statewide sheet")
        rows.append([county, norm_precinct(precinct), office, dist, cand,
                     party, votes, "" if vtd is None else str(vtd).strip()])
    return rows


def read_wide(sheet, county_name):
    """Parse one 2022-style wide county sheet into output rows."""
    rows = [r for r in sheet.iter_rows(values_only=True)
            if not all(v is None for v in r)]
    hdr = rows[0]
    n_lead, name_idx, vtd_idx = 0, None, None
    for k, v in enumerate(hdr):
        if v is None or not isinstance(v, str) or not v.strip():
            # None header ahead of any title: an unlabeled ID/spacer
            # column (Johnson's second VTD column). Keep scanning and
            # treat it as a leading column when a real title follows.
            if any(isinstance(nxt, str) and nxt.strip() and
                   not any(x in nxt.upper() for x in ('PRECINCT', 'VTD'))
                   for nxt in hdr[k + 1:]):
                n_lead = k + 1
                continue
            break
        label = v.upper()
        if "PRECINCT NAME" in label:
            name_idx = k
            n_lead = k + 1
        elif "VTD" in label:
            vtd_idx = k
            n_lead = k + 1
        elif "PRECINCT" in label or "COUNTY NUMBER" in label or \
                "REGISTERED VOTERS" in label or "BALLOTS CAST" in label:
            n_lead = k + 1  # trailing 2 are meta columns, not votes
        else:
            break
    if name_idx is None:
        sys.exit(f"{county_name}: no PRECINCT NAME column in {tuple(hdr[:3])}")
    vidx = list(range(n_lead, sheet.max_column))

    start = None
    for i in range(1, len(rows)):
        r = rows[i]
        if any(isinstance((r[j] if j < len(r) else None), (int, float))
               or (isinstance((r[j] if j < len(r) else None), str)
                   and ("redact" in r[j].lower()
                        or "ksa 25-2701" in r[j].lower())) for j in vidx):
            start = i
            break
    if start is None:
        raise ValueError(f"{county_name}: no data rows")
    cd_row = rows[start - 1]
    party_row = None
    if start >= 3:
        pvals = rows[1]
        cells = {str(pvals[j]).strip().lower()
                 for j in vidx if j < len(pvals) and pvals[j] is not None}
        if cells and cells <= PARTY_ROW_SET:
            party_row = pvals

    # Column map; None titles either forward-fill (merged races) or the
    # column is a spacer before the first real title (Johnson's None col).
    cols = []
    non_counter = {}
    last_title = None
    for j in vidx:
        tval = hdr[j] if j < len(hdr) else None
        if tval is not None and str(tval).strip():
            last_title = tval
        if last_title is None:
            continue  # spacer column (Johnson's None between VTD and votes)
        office, dist, extra, t_party = parse_title(last_title)
        if office == "Constitutional Amendment":
            num = extra
            if FILE_AMENDMENT["num"] and num and num != FILE_AMENDMENT["num"]:
                raise ValueError(f"{county_name}: amendment number {num} "
                                 f"!= file {FILE_AMENDMENT['num']}")
            office = FILE_AMENDMENT["office"] or office
        party = ""
        if party_row is not None:
            pv = str(party_row[j]).strip().lower() if party_row[j] else ""
            if pv in PARTY_TOKENS:
                party = PARTY_TOKENS[pv]
        cand_raw = cd_row[j] if j < len(cd_row) else None
        cand_name = "" if cand_raw is None else str(cand_raw).strip()
        if not cand_name:
            raise ValueError(f"{county_name} col@{j} ({last_title!r}): "
                             "no candidate name")
        c_party, stripped = strip_party(cand_name)
        if cand_name.upper() == "NON":
            # Some Shawnee amendment sheets label the Yes/No columns
            # only with a NON party row; assign by position.
            if not office.startswith("Constitutional Amendment"):
                raise ValueError(f"{county_name} col@{j} ({last_title!r}): "
                                 "NON candidate outside amendment race")
            idx = non_counter.get((office, dist), 0)
            non_counter[(office, dist)] = idx + 1
            if idx >= 2:
                raise ValueError(f"{county_name} col@{j} ({last_title!r}): "
                                 "more than two NON amendment columns")
            vote = "YES" if idx == 0 else "NO"
            canonical, dist = retention_candidate(office, dist, vote, None,
                                                  county_name, last_title)
            cols.append((j, office, dist, canonical, ""))
            continue
        if stripped.lower() == "write-in":
            cols.append((j, office, dist, "Write-in", ""))
            continue
        if not party and c_party:
            party = c_party
        elif not party and t_party:
            party = t_party
        cname = stripped if c_party is not None else cand_name

        if cname.lower() in ("yes", "no"):
            # Retention/Yes-No column; judge name comes from the title.
            # Amendment questions carry a number, not a judge name.
            vote = cname.upper()
            target = None
            if not office.startswith("Constitutional Amendment"):
                target = extra if str(extra or "").strip() else None
            canonical, dist = retention_candidate(
                office, dist, vote, target, county_name, last_title)
        else:
            dist_eff = dist
            if office in ("District Attorney", "District Magistrate Judge",
                          "District Court Judge") and not dist_eff:
                dist_eff = COUNTY_DISTRICT.get(county_name, "")
            canonical, party, adopted = resolve_candidate(cname, office,
                                                          dist_eff, party)
            if adopted:
                dist = adopted
            elif not dist:
                dist = dist_eff
        cols.append((j, office, dist, canonical, party))
    if not cols:
        raise ValueError(f"{county_name}: no vote columns found")

    # Data rows run until the COUNTY TOTALS row (label sits in a lead col).
    out = []
    totals = None
    body_end = len(rows)
    for i, r in enumerate(rows[start:], start):
        if any(v is not None and str(v).strip().upper() == "COUNTY TOTALS"
               for v in r[:max(n_lead, 1)]):
            totals = r
            body_end = i
            break
        pname = r[name_idx] if name_idx < len(r) else None
        if pname is None:
            continue
        vtd = ""
        if vtd_idx is not None and r[vtd_idx] is not None:
            v = r[vtd_idx]
            vtd = str(int(v)) if isinstance(v, float) else str(v).strip()
        for (j, office, dist, canonical, party) in cols:
            v = as_int(r[j]) if j < len(r) else 0
            out.append([county_name, norm_precinct(pname), office, dist,
                        canonical, party, "" if v is None else v, vtd])

    report = []
    if totals is None:
        report.append("no COUNTY TOTALS row; validation skipped")
    else:
        sums, reds = defaultdict(int), defaultdict(int)
        for r in rows[start:body_end]:
            for j in vidx:
                if j >= len(r):
                    continue
                v = as_int(r[j])
                if v is None:
                    reds[j] += 1
                else:
                    sums[j] += v
        for (j, office, dist, canonical, party) in cols:
            label = f"{canonical[:40]}@{j}"
            tv = as_int(totals[j]) if j < len(totals) else None
            if tv is None:
                report.append(f"col@{j} ({canonical[:40]}): totals cell "
                              "not numeric")
            elif sums[j] > tv:
                report.append(f"col@{j} ({canonical[:40]}): sums {sums[j]} "
                              f"EXCEEDS totals {tv}")
            elif sums[j] != tv:
                report.append(f"col@{j} ({label}): sums {sums[j]}, short "
                              f"of totals {tv} by {tv - sums[j]}"
                              + (f" ({reds[j]} redacted)" if reds[j]
                                 else " (NO redactions!)"))
    return out, report


def process_election(kind):
    subdir, out_name = ELECTIONS[kind]
    files = sorted(glob.glob(os.path.join(SRC, subdir, "*.xlsx")))
    if not files:
        sys.exit(f"no xlsx files in {os.path.join(SRC, subdir)}")

    all_rows, per_file = [], []
    for f in files:
        base = os.path.basename(f)
        if "Turnout-Information" in base:
            warnings.append(f"{base}: turnout file, skipped")
            continue
        wb = openpyxl.load_workbook(f, read_only=True, data_only=True)
        sheets = wb.sheetnames
        FILE_AMENDMENT["num"] = None
        FILE_AMENDMENT["office"] = None
        m = re.search(r"Question-?(\d+)", base)
        if m:
            FILE_AMENDMENT["num"] = m.group(1)
        main_rows = read_main(wb[sheets[0]])
        n = len(main_rows)
        all_rows.extend(main_rows)
        for s in sheets[1:]:
            county = WIDE_COUNTIES.get(s.upper())
            if county is None:
                sys.exit(f"{base}: unknown sheet {s!r}")
            wrows, wreport = read_wide(wb[s], county)
            all_rows.extend(wrows)
            warnings.extend(f"{base}: {m}" for m in wreport)
            n += len(wrows)
        per_file.append((base, n))
        wb.close()

    keyed = sorted(enumerate(all_rows),
                   key=lambda t: (t[1][0].lower(),
                                  re.sub(r"[^a-z0-9]", "", str(t[1][1]).lower()),
                                  t[0]))
    rows_out = [r for _, r in keyed]

    # Same county/precinct/race rows can legitimately repeat with a
    # different VTD (ballot-geography splits in the source), so the
    # duplicate check includes the VTD. The primary KS-House file's
    # Shawnee sheet also repeats the State Board of Education race the
    # dedicated SBOE file carries; identical copies are merged.
    seen = {}
    dropped = 0
    unique_rows = []
    for r in rows_out:
        k = (r[0], r[1], r[2], r[3], r[4], r[5], r[7])
        if k in seen:
            if seen[k] == r[6]:
                dropped += 1
                continue
            sys.exit(f"duplicate output row with differing votes: {k}")
        seen[k] = r[6]
        unique_rows.append(r)
    if dropped:
        warnings.append(f"{dropped} identical duplicate row(s) dropped")
    rows_out = unique_rows
    counties_out = sorted({r[0] for r in rows_out})
    if len(counties_out) != 105:
        warnings.append(f"only {len(counties_out)} counties in output")

    out_path = os.path.join(REPO, "2022", out_name)
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "w", newline="") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(["county", "precinct", "office", "district", "candidate",
                    "party", "votes", "vtd"])
        for r in rows_out:
            w.writerow(r)

    print(f"wrote {out_path}: {len(rows_out)} rows, "
          f"{len(counties_out)} counties")
    for base, n in per_file:
        print(f"  {base}: {n} rows")
    tallies, blanks = defaultdict(int), defaultdict(int)
    for r in rows_out:
        key = (r[2], str(r[3]), r[4], r[5])
        if r[6] == "":
            blanks[key] += 1
        else:
            tallies[key] += r[6]
    print("\nstatewide votes by office/district/candidate:")
    cur = None
    for k in sorted(tallies, key=lambda k: (k[0], k[1], k[2], k[3])):
        if k[:2] != cur:
            cur = k[:2]
            print(f"  {k[0]}" + (f" {k[1]}" if k[1] else ""))
        extra = f"  [{blanks[k]} redacted precincts]" if k in blanks else ""
        print(f"    {k[2]:44s} {k[3]:12s} {tallies[k]:>9d}{extra}")
    if warnings:
        print("\nwarnings:")
        for wmsg in warnings:
            print("  -", wmsg)


def main():
    kind = sys.argv[1] if len(sys.argv) > 1 else None
    if kind in ("primary", "general"):
        process_election(kind)
    else:
        process_election("primary")
        process_election("general")


if __name__ == "__main__":
    main()
