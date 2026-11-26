import os
import tempfile
import unittest
from decimal import Decimal

import expo_engine as eng

CRIT = ["innovation", "technical_depth", "demo", "presentation", "documentation"]
RUBRIC = "criterion,weight\ninnovation,20\ntechnical_depth,30\ndemo,20\npresentation,15\ndocumentation,15\n"


def uni(s):
    """Uniform vector: every criterion = s, judge total = 10*s."""
    return (s,) * 5


def build(teams, sheets, penalties="", rubric=RUBRIC):
    """teams: [(id, category, members)], sheets: {team: {judge: vector}}.
    A vector entry of None omits the line; a str is written as-is."""
    d = tempfile.mkdtemp()
    p = lambda n: os.path.join(d, n)
    with open(p("teams.csv"), "w") as f:
        f.write("team_id,name,category,members\n")
        for tid, cat, m in teams:
            f.write(f"{tid},Team {tid},{cat},{m}\n")
    with open(p("rubric.csv"), "w") as f:
        f.write(rubric)
    with open(p("scores.csv"), "w") as f:
        f.write("judge,team,criterion,score\n")
        for tid, js in sheets.items():
            for j, vec in js.items():
                for c, s in zip(CRIT, vec):
                    if s is not None:
                        f.write(f"{j},{tid},{c},{s}\n")
    with open(p("penalties.csv"), "w") as f:
        f.write("team_id,type\n" + penalties)
    return eng.run(p("teams.csv"), p("rubric.csv"), p("scores.csv"), p("penalties.csv"))


def three(*s):
    return {f"J{i+1}": uni(v) for i, v in enumerate(s)}


class Tests(unittest.TestCase):
    # BR-01
    def test_weighted_score(self):
        rub = {"innovation": Decimal(20), "technical_depth": Decimal(30), "demo": Decimal(20),
               "presentation": Decimal(15), "documentation": Decimal(15)}
        self.assertEqual(eng.judge_total(dict(zip(CRIT, uni(10))), rub), Decimal("100.00"))
        self.assertEqual(eng.judge_total(dict(zip(CRIT, uni(0))), rub), Decimal("0.00"))
        self.assertEqual(eng.judge_total(dict(zip(CRIT, (9, 8, 8, 9, 9))), rub), Decimal("85.00"))
        self.assertEqual(eng.judge_total(dict(zip(CRIT, (7, 8, 9, 7, 7))), rub), Decimal("77.00"))

    def test_weights_must_total_100(self):
        with self.assertRaises(eng.InputError):
            build([("T1", "IOT", 2)], {}, rubric="criterion,weight\ninnovation,50\ntechnical_depth,30\ndemo,10\n")

    # BR-02
    def test_exactly_three_all_averaged(self):
        r = build([("T1", "IOT", 2)], {"T1": three(9, 8, 4)})
        self.assertEqual(r.teams["T1"].final, Decimal("70.00"))

    def test_four_or_more_drop_high_low(self):
        r = build([("T1", "IOT", 2)], {"T1": {"J1": uni(10), "J2": uni(8), "J3": uni(7), "J4": uni(2)}})
        self.assertEqual(r.teams["T1"].final, Decimal("75.00"))      # (80+70)/2

    def test_two_judges_tied_highest_drop_only_one(self):
        sheets = {"T1": {"J1": uni(9), "J2": uni(9), "J3": uni(8), "J4": uni(7), "J5": uni(6)}}
        r = build([("T1", "IOT", 2)], sheets)
        self.assertEqual(r.teams["T1"].sheets_used, 3)
        self.assertEqual(r.teams["T1"].final, Decimal("80.00"))      # (90+80+70)/3, not 75

    def test_two_judges_tied_lowest_drop_only_one(self):
        sheets = {"T1": {"J1": uni(9), "J2": uni(5), "J3": uni(5), "J4": uni(7)}}
        r = build([("T1", "IOT", 2)], sheets)
        self.assertEqual(r.teams["T1"].final, Decimal("60.00"))      # keep 50 and 70

    # BR-03 / BR-08
    def test_three_judges_one_bad_sheet_incomplete(self):
        sheets = {"T1": {"J1": uni(8), "J2": uni(8), "J3": (8, 8, 11, 8, 8)}}
        r = build([("T1", "IOT", 2)], sheets)
        t = r.teams["T1"]
        self.assertEqual(t.status, eng.INCOMPLETE)
        self.assertIn(t, r.unranked)
        self.assertNotIn(t, r.ranked)

    def test_missing_criterion_discards_sheet(self):
        sheets = {"T1": {"J1": uni(9), "J2": uni(8), "J3": uni(7), "J4": (10, 10, 10, 10, None)}}
        r = build([("T1", "IOT", 2)], sheets)
        t = r.teams["T1"]
        self.assertEqual(t.sheets_used, 3)                           # 3 left -> no drop
        self.assertEqual(t.final, Decimal("80.00"))
        self.assertTrue(any("missing documentation" in l for l in r.log))

    def test_invalid_scores_rejected(self):
        for bad in ("7.5", "-1", "11", "abc", ""):
            sheets = {"T1": {"J1": uni(8), "J2": uni(8), "J3": (8, 8, bad, 8, 8)}}
            r = build([("T1", "IOT", 2)], sheets)
            self.assertEqual(r.teams["T1"].status, eng.INCOMPLETE, bad)
        r = build([("T1", "IOT", 2)], {"T1": {"J1": uni(0), "J2": uni(10), "J3": uni(5)}})
        self.assertEqual(r.teams["T1"].status, eng.RANKED)           # 0 and 10 are legal

    def test_no_sheets_at_all(self):
        r = build([("T1", "IOT", 2)], {})
        self.assertEqual(r.teams["T1"].status, eng.INCOMPLETE)

    # BR-04
    def test_penalties_apply_after_aggregation(self):
        sheets = {"T1": {"J1": uni(10), "J2": uni(8), "J3": uni(7), "J4": uni(2)}}
        r = build([("T1", "IOT", 2)], sheets, "T1,LATE\n")
        t = r.teams["T1"]
        self.assertEqual(t.base, Decimal("75.00"))
        self.assertEqual(t.final, Decimal("70.00"))

    def test_penalty_floor_at_zero(self):
        r = build([("T1", "IOT", 2)], {"T1": three(1, 1, 1)}, "T1,LATE\nT1,VIOLATION\n")
        self.assertEqual(r.teams["T1"].final, Decimal("0.00"))
        self.assertEqual(r.teams["T1"].status, eng.RANKED)           # 0 is not disqualification

    def test_plagiarism_disqualifies(self):
        r = build([("T1", "IOT", 2), ("T2", "IOT", 2)],
                  {"T1": three(10, 10, 10), "T2": three(5, 5, 5)}, "T1,PLAGIARISM\nT1,LATE\n")
        t = r.teams["T1"]
        self.assertEqual((t.status, t.final), (eng.DISQUALIFIED, Decimal("0.00")))
        self.assertEqual([x.team_id for x in r.ranked], ["T2"])

    def test_plagiarism_on_incomplete_team(self):
        r = build([("T1", "IOT", 2)], {"T1": three(5, 5)}, "T1,PLAGIARISM\n")
        self.assertEqual(r.teams["T1"].status, eng.DISQUALIFIED)

    # BR-05
    def test_tie_on_everything_but_id(self):
        teams = [("T9", "IOT", 3), ("T2", "IOT", 3), ("T5", "IOT", 3)]
        sheets = {t[0]: three(7, 7, 7) for t in teams}
        r = build(teams, sheets)
        self.assertEqual([t.team_id for t in r.ranked], ["T2", "T5", "T9"])

    def test_tiebreak_order(self):
        # Same final 70.00 for all four.
        # A: tech 7 demo 7 | B: tech 8 demo 4 | C: tech 7 demo 7 but 2 members | D: tech 7 demo 8
        def one(vec):
            return {"J1": vec, "J2": vec, "J3": vec}
        # Search for score vectors whose judge total is exactly 70.00
        # (weights 20/30/20/15/15, total = sum(score*weight)/10).
        w = (20, 30, 20, 15, 15)
        def total(v):
            return sum(a * b for a, b in zip(v, w))
        cands = [(a, b, c, d, e) for a in range(11) for b in range(11) for c in range(11)
                 for d in range(11) for e in range(11) if total((a, b, c, d, e)) == 700]
        pick = lambda tech, demo: next(v for v in cands if v[1] == tech and v[2] == demo)
        teams = [("TA", "IOT", 3), ("TB", "IOT", 3), ("TC", "IOT", 2), ("TD", "IOT", 3)]
        sheets = {
            "TA": one(pick(7, 7)),
            "TB": one(pick(8, 4)),
            "TC": one(pick(7, 7)),
            "TD": one(pick(7, 8)),
        }
        r = build(teams, sheets)
        self.assertTrue(all(t.final == Decimal("70.00") for t in r.ranked))
        # tech: TB(8) first; then demo: TD(8) over TA/TC(7); then fewer members: TC before TA
        self.assertEqual([t.team_id for t in r.ranked], ["TB", "TD", "TC", "TA"])

    # BR-06
    def test_category_with_exactly_three_gets_award(self):
        teams = [(f"T{i}", "POWER", 2) for i in range(1, 4)]
        r = build(teams, {"T1": three(5, 5, 5), "T2": three(9, 9, 9), "T3": three(7, 7, 7)})
        self.assertEqual(r.category_awards["POWER"].team_id, "T2")

    def test_category_with_two_gets_none(self):
        teams = [(f"T{i}", "POWER", 2) for i in range(1, 3)]
        r = build(teams, {"T1": three(5, 5, 5), "T2": three(9, 9, 9)})
        self.assertIsNone(r.category_awards["POWER"])

    def test_incomplete_and_dq_do_not_count_toward_three(self):
        teams = [(f"T{i}", "POWER", 2) for i in range(1, 5)]
        sheets = {"T1": three(5, 5, 5), "T2": three(9, 9, 9), "T3": three(7, 7, 7), "T4": three(8, 8)}
        r = build(teams, sheets, "T3,PLAGIARISM\n")
        self.assertIsNone(r.category_awards["POWER"])

    # BR-07
    def test_best_demo_only_from_top_10(self):
        teams = [(f"T{i:02d}", "IOT", 2) for i in range(1, 12)]
        sheets = {f"T{i:02d}": three(5, 5, 5) for i in range(1, 11)}
        sheets["T11"] = {j: (0, 0, 10, 0, 0) for j in ("J1", "J2", "J3")}   # demo 10 but total 20
        r = build(teams, sheets)
        self.assertEqual(r.teams["T11"].rank, 11)
        self.assertEqual(r.best_demo.team_id, "T01")                     # best rank among 5.00 ties

    def test_team_can_win_category_and_special(self):
        teams = [(f"T{i}", "EMBEDDED", 2) for i in range(1, 4)]
        r = build(teams, {"T1": three(9, 9, 9), "T2": three(5, 5, 5), "T3": three(4, 4, 4)})
        self.assertEqual(r.category_awards["EMBEDDED"].team_id, "T1")
        self.assertEqual(r.best_demo.team_id, "T1")

    def test_no_ranked_teams(self):
        r = build([("T1", "IOT", 2)], {})
        self.assertIsNone(r.best_demo)
        self.assertIn("NO AWARD", r.render())

    def test_render_is_stable(self):
        r = build([("T1", "IOT", 2)], {"T1": three(8, 8, 8)})
        self.assertIn("   1  T1", r.render())


if __name__ == "__main__":
    unittest.main()
