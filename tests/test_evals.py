"""Categorization scoring against gold labels."""

from pipeline.evals import score

GOLD = {("payment", "1"): "INC-RENT", ("payment", "2"): "INC-RENT",
        ("expense", "16"): "EXP-MAINT"}


def pred(doc_type, ref, code):
    return (doc_type, ref, code, 0.9, "desc")


def test_ignores_predictions_without_gold():
    preds = [pred("payment", 1, "INC-RENT"), pred("payment", 999, "EXP-TAX")]
    s = score(preds, GOLD)
    assert s["total"] == 1 and s["hits"] == 1
    assert s["misses"] == []


def test_counts_per_class_and_lists_misses():
    preds = [pred("payment", 1, "INC-RENT"), pred("payment", 2, "EXP-SERV"),
             pred("expense", 16, "EXP-MAINT")]
    s = score(preds, GOLD)
    assert s["per_class"] == {"INC-RENT": [1, 2], "EXP-MAINT": [1, 1]}
    assert (s["hits"], s["total"]) == (2, 3)
    assert round(s["accuracy"], 1) == 66.7
    assert [(m[1], m[2], m[3]) for m in s["misses"]] == [(2, "INC-RENT", "EXP-SERV")]


def test_no_division_by_zero_when_nothing_to_score():
    assert score([], GOLD)["accuracy"] == 0
    assert score([pred("payment", 999, "INC-RENT")], GOLD)["accuracy"] == 0
