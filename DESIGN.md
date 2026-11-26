# Project Expo & Hackathon Scoring Engine: Design Document

Language: Python 3.10+ (standard library only). Entry point: `expo_engine.py`.

```
python expo_engine.py --teams teams.csv --rubric rubric.csv \
                      --scores scores.csv --penalties penalties.csv
```

Leaderboard and awards print to **stdout**; warnings/errors (rejected lines, discarded sheets, dropped judges) print to **stderr**, so stdout can be diffed against an expected-output file. Fatal input problems (bad header, rubric weights not 100) exit with code 2.

## 1. Pipeline

```
load teams -> load rubric -> load score lines -> load penalties
      |
      v
per team:  collect judge sheets -> validate (BR-08) -> discard incomplete (BR-03)
           -> need >= 3 (BR-02) -> drop 1 high + 1 low if >= 4 (BR-02) -> average
           -> THEN apply penalties (BR-04)
      |
      v
rank (BR-05) -> category awards (BR-06) -> Best Demo (BR-07) -> print
```

All money-like arithmetic uses `Decimal` with `ROUND_HALF_UP` (never binary floats), so 2-decimal results are exact and reproducible.

## 2. Input formats (CSV with header; blank lines and `#` comments ignored)

| File | Columns | Notes |
|---|---|---|
| teams.csv | `team_id,name,category,members` | category in EMBEDDED, IOT, COMMUNICATION, POWER |
| rubric.csv | `criterion,weight` | weights must total exactly 100; must include `technical_depth` and `demo` |
| scores.csv | `judge,team,criterion,score` | one line per criterion per judge per team |
| penalties.csv | `team_id,type` | type = LATE, VIOLATION, PLAGIARISM (aliases LATE_SUBMISSION, RULE_VIOLATION, PLAGIARISM_FLAG) |

## 3. Business rule register

| ID | Rule | Where implemented |
|---|---|---|
| **BR-01** | Weighted score per judge: sum(score x weight) / 10, weights total 100, giving 0-100 to 2 dp. | `judge_total`, `load_rubric` |
| **BR-02** | Judge aggregation: at least 3 complete sheets else INCOMPLETE. With 4 or more, drop exactly one highest and one lowest judge total, then average. With exactly 3, average all. | `evaluate_team` |
| **BR-03** | Missing criterion: a sheet missing any criterion for a team is discarded for that team and logged. If fewer than 3 sheets remain, team is INCOMPLETE and unranked. | `evaluate_team` |
| **BR-04** | Penalties after aggregation: LATE -5, VIOLATION -10 (stack; each type counted once), floor at 0. PLAGIARISM sets final to 0 and status DISQUALIFIED. | `apply_penalties` |
| **BR-05** | Tie-break on equal final score: higher technical-depth average, then higher demo average, then fewer members, then team ID. | `rank_key` |
| **BR-06** | Category award: best ranked team in each category; a category with fewer than 3 ranked teams gets no award. | `run` |
| **BR-07** | Best Demo: highest demo average among the top 10 overall. A team may win both a category and a special award. | `run` |
| **BR-08** | Score validation: a score that is not a whole number 0-10 is rejected with an error, and that makes the sheet incomplete. | `parse_score`, `load_scores` |

Note: the brief's numbered list merged the missing-criterion rule and the penalty rule into one item; they are registered separately here as BR-03 and BR-04.

## 4. Decisions on points the brief leaves open

1. **Which sheets feed tech/demo averages (BR-05, BR-07)?** The sheets that were *kept* after the drop, i.e. the same sheets that produced the score. This keeps the tie-break consistent with the number being tie-broken.
2. **Several judges tied for highest/lowest (BR-02).** Sheets are sorted by (total, judge id); the first and last are dropped. So exactly one is dropped, deterministically, and the same input always gives the same output.
3. **Score format (BR-08).** Only plain digits `0`-`10` are accepted. `7.5`, `7.0`, `-1`, `11`, `abc` and empty are rejected.
4. **Duplicate line** for the same judge/team/criterion: error logged, the sheet is treated as incomplete (the data is ambiguous). **Unknown team or criterion**: line ignored and logged; it does not affect any sheet.
5. **Disqualified vs incomplete.** A plagiarism flag always wins: a flagged team is DISQUALIFIED even if it was also INCOMPLETE. Both statuses are unranked and are listed in the UNRANKED section, and neither counts toward the "3 ranked teams" category minimum.
6. **Score of 0 is still ranked.** A penalty that floors a team at 0.00 does not disqualify it; only the plagiarism flag does.
7. **Best Demo ties** go to the team with the better overall rank. Comparison uses the 2-dp averages shown on the leaderboard.
8. **Team ID ordering** is plain string order (`T10` sorts before `T2`), so use zero-padded IDs.
9. A penalised team can still win Best Demo (the rule looks only at the top-10 membership and demo average).

## 5. Edge cases and where they are tested (`test_expo_engine.py`)

| Edge case | Test |
|---|---|
| Exactly 3 judges and one bad sheet | `test_three_judges_one_bad_sheet_incomplete` |
| Two judges tied for highest (drop only one) | `test_two_judges_tied_highest_drop_only_one` |
| Penalty pushing score below 0 | `test_penalty_floor_at_zero` |
| Category with exactly 3 ranked teams | `test_category_with_exactly_three_gets_award` |
| Tie on every key except team ID | `test_tie_on_everything_but_id` |
| Full tie-break order | `test_tiebreak_order` |
| Invalid scores (7.5, -1, 11, abc, empty) | `test_invalid_scores_rejected` |

Run: `python -m unittest test_expo_engine -v` (23 tests).

## 6. Viva notes

**Drop-high-low aggregation (BR-02).** Judges differ in strictness and occasionally one is an outlier (a harsh or generous sheet). Averaging all sheets lets a single outlier move a team's score by (outlier gap)/n. Dropping one highest and one lowest total is a *trimmed mean*: it discards the extremes and averages the middle, which is far less sensitive to one unusual judge. It needs at least 4 sheets because with 3, dropping two leaves a single judge deciding alone, so with exactly 3 all are averaged. We drop only one of each even if totals tie, because trimming is about removing one extreme per side, not every sheet that equals the extreme.

**Why penalties come after aggregation (BR-04).** A penalty is a fact about the *team* (it submitted late, it broke a rule), not an opinion of any single judge. Subtracting it before aggregation would let the drop-high-low step treat it as judge noise, and per-judge flooring at 0 would change the outcome (a team with low sheets would lose less than 5 points). Applying it once to the final aggregated score means the penalty is always exactly the stated number of points, can never be "dropped" as an outlier, and the floor at 0 is applied a single time. The plagiarism rule (score forced to 0, DISQUALIFIED) is the same idea: it is a team-level verdict that overrides whatever the judges scored.
