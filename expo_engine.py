#!/usr/bin/env python3
"""Project Expo & Hackathon Scoring and Ranking Engine (ECE department).

Usage:
    python expo_engine.py --teams teams.csv --rubric rubric.csv \
                          --scores scores.csv --penalties penalties.csv

Leaderboard / awards go to stdout. Warnings and errors (rejected lines,
discarded sheets, dropped judges) go to stderr so stdout stays comparable
against an expected-output file.

Business rules are tagged BR-01 .. BR-08 in the comments; see DESIGN.md.
All arithmetic uses Decimal with ROUND_HALF_UP so results are exact.
"""
from __future__ import annotations

import argparse
import csv
import re
import sys
from dataclasses import dataclass, field
from decimal import Decimal, ROUND_HALF_UP
from typing import Dict, List, Optional, Tuple

CATEGORIES = ("EMBEDDED", "IOT", "COMMUNICATION", "POWER")
TWO_DP = Decimal("0.01")
HUNDRED = Decimal(100)
TEN = Decimal(10)

MIN_SHEETS = 3                 # BR-02
DROP_THRESHOLD = 4             # BR-02: drop high/low when >= 4 sheets
MIN_TEAMS_FOR_CATEGORY_AWARD = 3   # BR-06
TOP_N_FOR_SPECIAL = 10         # BR-07

PENALTY_POINTS = {"LATE": Decimal(5), "VIOLATION": Decimal(10)}   # BR-04
PENALTY_ALIASES = {
    "LATE": "LATE", "LATE_SUBMISSION": "LATE",
    "VIOLATION": "VIOLATION", "RULE_VIOLATION": "VIOLATION",
    "PLAGIARISM": "PLAGIARISM", "PLAGIARISM_FLAG": "PLAGIARISM",
}

RANKED, INCOMPLETE, DISQUALIFIED = "RANKED", "INCOMPLETE", "DISQUALIFIED"


class InputError(Exception):
    """Fatal problem with an input file (bad header, weights != 100...)."""


def q2(value) -> Decimal:
    return Decimal(value).quantize(TWO_DP, rounding=ROUND_HALF_UP)


def mean2(values) -> Decimal:
    values = list(values)
    return q2(sum((Decimal(v) for v in values), Decimal(0)) / len(values))


# --------------------------------------------------------------------- data
@dataclass
class Team:
    team_id: str
    name: str
    category: str
    members: int
    status: str = INCOMPLETE
    reason: str = ""
    sheets_used: int = 0
    base: Optional[Decimal] = None      # aggregated score before penalties
    penalty_points: Decimal = Decimal(0)
    penalties: List[str] = field(default_factory=list)
    final: Optional[Decimal] = None
    tech_avg: Optional[Decimal] = None
    demo_avg: Optional[Decimal] = None
    rank: Optional[int] = None


@dataclass
class Sheet:
    scores: Dict[str, int] = field(default_factory=dict)
    invalid: List[str] = field(default_factory=list)   # BR-08 / duplicates


@dataclass
class Result:
    teams: Dict[str, Team]
    ranked: List[Team]
    unranked: List[Team]
    category_awards: Dict[str, Optional[Team]]
    category_counts: Dict[str, int]
    best_demo: Optional[Team]
    log: List[str]

    def render(self) -> str:
        return render(self)


# ------------------------------------------------------------------ loading
def read_rows(path: str, columns: Tuple[str, ...], log: List[str]):
    """Yield (line_no, {column: value}) from a CSV with a header row.
    Blank lines and lines starting with '#' are ignored."""
    rows = []
    header = None
    try:
        fh = open(path, newline="", encoding="utf-8-sig")
    except OSError as exc:
        raise InputError(f"cannot open {path}: {exc.strerror}") from exc
    with fh:
        for n, line in enumerate(fh, 1):
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            cells = [c.strip() for c in next(csv.reader([line]))]
            if header is None:
                header = [c.lower() for c in cells]
                missing = [c for c in columns if c not in header]
                if missing:
                    raise InputError(f"{path}: missing column(s): {', '.join(missing)}")
                continue
            if len(cells) != len(header):
                log.append(f"ERROR {path} line {n}: expected {len(header)} fields, got {len(cells)}; line ignored")
                continue
            rows.append((n, dict(zip(header, cells))))
    if header is None:
        raise InputError(f"{path}: file is empty")
    return rows


def load_teams(path: str, log: List[str]) -> Dict[str, Team]:
    teams: Dict[str, Team] = {}
    for n, r in read_rows(path, ("team_id", "name", "category", "members"), log):
        tid = r["team_id"]
        cat = r["category"].upper()
        if not tid:
            log.append(f"ERROR {path} line {n}: empty team_id; line ignored")
        elif tid in teams:
            log.append(f"ERROR {path} line {n}: duplicate team {tid}; line ignored")
        elif cat not in CATEGORIES:
            log.append(f"ERROR {path} line {n}: team {tid} has unknown category '{r['category']}'; team not registered")
        elif not re.fullmatch(r"[0-9]+", r["members"]) or int(r["members"]) < 1:
            log.append(f"ERROR {path} line {n}: team {tid} has invalid member count '{r['members']}'; team not registered")
        else:
            teams[tid] = Team(tid, r["name"], cat, int(r["members"]))
    return teams


def load_rubric(path: str, log: List[str]) -> Dict[str, Decimal]:
    rubric: Dict[str, Decimal] = {}
    for n, r in read_rows(path, ("criterion", "weight"), log):
        crit = r["criterion"].lower()
        try:
            w = Decimal(r["weight"])
        except Exception:
            raise InputError(f"{path} line {n}: weight '{r['weight']}' is not a number")
        if w < 0:
            raise InputError(f"{path} line {n}: negative weight for {crit}")
        if crit in rubric:
            raise InputError(f"{path} line {n}: duplicate criterion {crit}")
        rubric[crit] = w
    total = sum(rubric.values(), Decimal(0))
    if total != HUNDRED:                                         # BR-01
        raise InputError(f"{path}: weights total {total}, must be exactly 100")
    for needed in ("technical_depth", "demo"):                   # tie-break keys
        if needed not in rubric:
            raise InputError(f"{path}: rubric must contain '{needed}' (used by tie-break and Best Demo)")
    return rubric


def parse_score(raw: str) -> int:
    """BR-08: integer 0..10 only. Raises ValueError with a reason."""
    if not re.fullmatch(r"[0-9]+", raw):
        raise ValueError(f"score '{raw}' is not a whole number")
    value = int(raw)
    if value > 10:
        raise ValueError(f"score {value} is outside 0-10")
    return value


def load_scores(path: str, teams: Dict[str, Team], rubric: Dict[str, Decimal],
                log: List[str]) -> Dict[str, Dict[str, Sheet]]:
    """Returns {team_id: {judge: Sheet}}."""
    sheets: Dict[str, Dict[str, Sheet]] = {}
    for n, r in read_rows(path, ("judge", "team", "criterion", "score"), log):
        judge, tid, crit = r["judge"], r["team"], r["criterion"].lower()
        if tid not in teams:
            log.append(f"ERROR {path} line {n}: unknown team {tid}; line ignored")
            continue
        if not judge:
            log.append(f"ERROR {path} line {n}: empty judge id; line ignored")
            continue
        if crit not in rubric:
            log.append(f"ERROR {path} line {n}: unknown criterion '{r['criterion']}' (judge {judge}, team {tid}); line ignored")
            continue
        sheet = sheets.setdefault(tid, {}).setdefault(judge, Sheet())
        try:
            value = parse_score(r["score"])
        except ValueError as exc:                                 # BR-08
            msg = f"line {n}: {exc} ({crit})"
            sheet.invalid.append(msg)
            log.append(f"ERROR {path} {msg}; sheet {judge}/{tid} is now incomplete")
            continue
        if crit in sheet.scores:
            msg = f"line {n}: duplicate {crit} score"
            sheet.invalid.append(msg)
            log.append(f"ERROR {path} {msg}; sheet {judge}/{tid} is now incomplete")
            continue
        sheet.scores[crit] = value
    return sheets


def load_penalties(path: str, teams: Dict[str, Team], log: List[str]) -> Dict[str, List[str]]:
    result: Dict[str, List[str]] = {}
    for n, r in read_rows(path, ("team_id", "type"), log):
        tid = r["team_id"]
        ptype = PENALTY_ALIASES.get(r["type"].upper().replace(" ", "_"))
        if tid not in teams:
            log.append(f"ERROR {path} line {n}: unknown team {tid}; penalty ignored")
        elif ptype is None:
            log.append(f"ERROR {path} line {n}: unknown penalty type '{r['type']}' for {tid}; penalty ignored")
        elif ptype in result.get(tid, []):
            log.append(f"WARN {path} line {n}: duplicate {ptype} penalty for {tid}; applied once")
        else:
            result.setdefault(tid, []).append(ptype)
    return result


# --------------------------------------------------------------- scoring
def judge_total(scores: Dict[str, int], rubric: Dict[str, Decimal]) -> Decimal:
    """BR-01: sum(score x weight) / 10 -> 0..100 (weights total 100, score/10)."""
    return q2(sum((Decimal(scores[c]) * w for c, w in rubric.items()), Decimal(0)) / TEN)


def evaluate_team(team: Team, sheets: Dict[str, Sheet], rubric: Dict[str, Decimal],
                  log: List[str]) -> None:
    usable: List[Tuple[Decimal, str, Sheet]] = []
    for judge in sorted(sheets):
        sh = sheets[judge]
        missing = [c for c in rubric if c not in sh.scores]
        if sh.invalid:                                             # BR-08
            log.append(f"WARN team {team.team_id}: sheet from {judge} discarded (invalid line)")
        elif missing:                                              # BR-03
            log.append(f"WARN team {team.team_id}: sheet from {judge} discarded (missing {', '.join(missing)})")
        else:
            usable.append((judge_total(sh.scores, rubric), judge, sh))

    if len(usable) < MIN_SHEETS:                                   # BR-02 / BR-03
        team.status = INCOMPLETE
        team.reason = f"only {len(usable)} complete sheet(s), need {MIN_SHEETS}"
        log.append(f"WARN team {team.team_id}: INCOMPLETE ({team.reason})")
        return

    # Deterministic order: total, then judge id. Dropping index 0 and -1 removes
    # exactly ONE highest and ONE lowest even when several judges tie.   BR-02
    usable.sort(key=lambda t: (t[0], t[1]))
    kept = usable
    if len(usable) >= DROP_THRESHOLD:
        kept = usable[1:-1]
        log.append(f"INFO team {team.team_id}: dropped lowest {usable[0][1]} ({usable[0][0]}) "
                   f"and highest {usable[-1][1]} ({usable[-1][0]})")
    team.sheets_used = len(kept)
    team.base = mean2(t[0] for t in kept)
    team.tech_avg = mean2(t[2].scores["technical_depth"] for t in kept)
    team.demo_avg = mean2(t[2].scores["demo"] for t in kept)
    team.final = team.base
    team.status = RANKED


def apply_penalties(team: Team, ptypes: List[str]) -> None:
    """BR-04: applied AFTER aggregation, floor at 0, plagiarism => 0 + DISQUALIFIED."""
    team.penalties = list(ptypes)
    if "PLAGIARISM" in ptypes:
        team.status = DISQUALIFIED
        team.reason = "plagiarism flag"
        team.final = Decimal("0.00")
        team.penalty_points = team.base if team.base is not None else Decimal(0)
        return
    if team.status != RANKED:
        return                      # INCOMPLETE teams have no score to penalise
    total = sum((PENALTY_POINTS[p] for p in ptypes), Decimal(0))
    team.penalty_points = total
    team.final = max(Decimal(0), team.base - total).quantize(TWO_DP)


def rank_key(t: Team):
    # BR-05: final desc, tech desc, demo desc, members asc, team id asc
    return (-t.final, -t.tech_avg, -t.demo_avg, t.members, t.team_id)


def run(teams_path: str, rubric_path: str, scores_path: str, penalties_path: Optional[str]) -> Result:
    log: List[str] = []
    teams = load_teams(teams_path, log)
    rubric = load_rubric(rubric_path, log)
    sheets = load_scores(scores_path, teams, rubric, log)
    penalties = load_penalties(penalties_path, teams, log) if penalties_path else {}

    for tid in sorted(teams):
        t = teams[tid]
        evaluate_team(t, sheets.get(tid, {}), rubric, log)         # aggregate first...
        apply_penalties(t, penalties.get(tid, []))                  # ...penalties second

    ranked = sorted((t for t in teams.values() if t.status == RANKED), key=rank_key)
    for i, t in enumerate(ranked, 1):
        t.rank = i
    unranked = sorted((t for t in teams.values() if t.status != RANKED), key=lambda t: t.team_id)

    counts = {c: 0 for c in CATEGORIES}
    awards: Dict[str, Optional[Team]] = {c: None for c in CATEGORIES}
    for t in ranked:                                                # ranked is best-first
        counts[t.category] += 1
        if awards[t.category] is None:
            awards[t.category] = t
    for c in CATEGORIES:                                            # BR-06
        if counts[c] < MIN_TEAMS_FOR_CATEGORY_AWARD:
            awards[c] = None

    best_demo = None                                                # BR-07
    top = ranked[:TOP_N_FOR_SPECIAL]
    if top:
        best_demo = max(top, key=lambda t: (t.demo_avg, -t.rank))   # tie -> better overall rank

    return Result(teams, ranked, unranked, awards, counts, best_demo, log)


# --------------------------------------------------------------- output
def render(res: Result) -> str:
    out: List[str] = []
    out.append("=== LEADERBOARD ===")
    out.append(f"{'Rank':>4}  {'Team':<6} {'Name':<22} {'Category':<14} {'Base':>7} {'Pen':>6} {'Final':>7} {'Tech':>5} {'Demo':>5} {'Mem':>3}")
    for t in res.ranked:
        pen = f"-{t.penalty_points}" if t.penalty_points else "0"
        out.append(f"{t.rank:>4}  {t.team_id:<6} {t.name[:22]:<22} {t.category:<14} {t.base:>7} {pen:>6} {t.final:>7} {t.tech_avg:>5} {t.demo_avg:>5} {t.members:>3}")
    if not res.ranked:
        out.append("(no ranked teams)")
    out.append("")
    out.append("=== UNRANKED ===")
    for t in res.unranked:
        score = f"final {t.final}" if t.final is not None else "no score"
        out.append(f"{t.team_id:<6} {t.name[:22]:<22} {t.category:<14} {t.status:<12} {score} ({t.reason})")
    if not res.unranked:
        out.append("(none)")
    out.append("")
    out.append("=== CATEGORY AWARDS ===")
    for c in CATEGORIES:
        w = res.category_awards[c]
        if w:
            out.append(f"{c:<14} {w.team_id} {w.name} (final {w.final}, overall rank {w.rank})")
        else:
            out.append(f"{c:<14} NO AWARD ({res.category_counts[c]} ranked team(s), minimum {MIN_TEAMS_FOR_CATEGORY_AWARD})")
    out.append("")
    out.append("=== SPECIAL AWARDS ===")
    b = res.best_demo
    if b:
        out.append(f"Best Demo      {b.team_id} {b.name} (demo avg {b.demo_avg}, overall rank {b.rank})")
    else:
        out.append("Best Demo      NO AWARD (no ranked teams)")
    return "\n".join(out)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Project Expo scoring and ranking engine")
    ap.add_argument("--teams", required=True)
    ap.add_argument("--rubric", required=True)
    ap.add_argument("--scores", required=True)
    ap.add_argument("--penalties")
    ap.add_argument("--quiet", action="store_true", help="do not print the warning/error log to stderr")
    args = ap.parse_args(argv)
    try:
        res = run(args.teams, args.rubric, args.scores, args.penalties)
    except InputError as exc:
        print(f"FATAL: {exc}", file=sys.stderr)
        return 2
    print(res.render())
    if not args.quiet:
        for line in res.log:
            print(line, file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
