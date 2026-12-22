"""The scorer counts honestly, and the README quotes what it counts."""
import json
import shutil
from pathlib import Path

from modules.flags.evaluate import evaluate, ratio

ROOT = Path(__file__).resolve().parent.parent


def test_counts_add_up_and_the_readme_matches():
    res = evaluate(ROOT / "data" / "synthetic_cases")
    for r in [*res["cases"], res["total"]]:
        assert r["correct"] + r["missed"] == r["planted"]
    assert all(m["cause"] and "not explained" not in m["cause"] for r in res["cases"] for m in r["missed_list"])
    assert res["statement"] in (ROOT / "README.md").read_text(encoding="utf-8")


def test_a_wrong_key_shows_up_as_a_miss_and_a_false_alarm(tmp_path):
    shutil.copytree(ROOT / "data/synthetic_cases/case_a", tmp_path / "case_a")
    key = tmp_path / "case_a/ground_truth.json"
    truth = json.loads(key.read_text(encoding="utf-8"))
    truth["planted"][0]["sources"][0]["line"] = 1
    key.write_text(json.dumps(truth), encoding="utf-8")
    (r,) = evaluate(tmp_path)["cases"]
    assert (r["correct"], r["missed"], r["false_alarms"]) == (6, 1, 1)


def test_ratio_without_data_is_not_a_number():
    assert ratio(0, 0) == "n/a (0/0)"
