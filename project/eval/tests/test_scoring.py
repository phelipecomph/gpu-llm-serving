import copy
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402

import scoring  # noqa: E402
from invoices import ground_truth, split_party  # noqa: E402

RAW = {
    "header": {"invoice_no": "97159829", "invoice_date": "09/18/2015",
               "seller": "Bradley-Andrade 9879 Elizabeth Common Lake Jonathan, RI 12335",
               "client": "Castro PLC Unit 9678 Box 9664 DPO AP 69387",
               "seller_tax_id": "985-73-8194", "client_tax_id": "994-72-1270", "iban": "GB81LZWO32519172531418"},
    "items": [{"item_desc": '12" Marble Lapis Inlay Chess Table Top With 2" Pieces & 15" Wooden Stand W537',
               "item_qty": "2,00", "item_net_price": "444,60", "item_net_worth": "889,20", "item_vat": "10%",
               "item_gross_worth": "978,12"}],
    "summary": {"total_net_worth": "$ 889,20", "total_vat": "$ 88,92", "total_gross_worth": "$ 978,12"},
}
GT = ground_truth(RAW)


def test_split_party():
    assert split_party(RAW["header"]["seller"]) == ("Bradley-Andrade", "9879 Elizabeth Common Lake Jonathan, RI 12335")
    assert split_party(RAW["header"]["client"]) == ("Castro PLC", "Unit 9678 Box 9664 DPO AP 69387")


def test_perfect_prediction_scores_one():
    agg, _ = scoring.score_documents([copy.deepcopy(GT)], [GT], [True], [True])
    for k in ("EMS", "ESS", "SSS", "DES"):
        assert agg[k] == pytest.approx(1.0, abs=1e-6)


def test_exact_ignores_whitespace_but_not_characters():
    p = copy.deepcopy(GT)
    p["summary"]["total_vat"] = "$88,92"          # spacing only: still exact
    p["summary"]["total_gross_worth"] = "$ 978,13"  # one digit off: wrong
    agg, _ = scoring.score_documents([p], [GT], [True], [True])
    assert agg["by_field"]["summary.total_vat"] == 1.0
    assert agg["by_field"]["summary.total_gross_worth"] == 0.0


def test_entity_partial_credit():
    p = copy.deepcopy(GT)
    p["header"]["seller_address"] = "9879 Elizabeth Common Lake Jonathan, Rl 12335"  # OCR I->l
    agg, _ = scoring.score_documents([p], [GT], [True], [True])
    assert 0.95 < agg["by_field"]["header.seller_address"] < 1.0


def test_semantic_rewards_meaning_over_wording():
    close = copy.deepcopy(GT)
    close["items"][0]["description"] = "Marble lapis inlay chess table top 12 inch with 2 inch pieces and wooden stand"
    far = copy.deepcopy(GT)
    far["items"][0]["description"] = "Stainless steel kitchen knife set"
    a, _ = scoring.score_documents([close], [GT], [True], [True])
    b, _ = scoring.score_documents([far], [GT], [True], [True])
    assert a["SSS"] > 0.85 > b["SSS"]


def test_missing_prediction_scores_zero_and_weights():
    agg, _ = scoring.score_documents([None], [GT], [False], [False])
    assert agg["EMS"] == agg["ESS"] == agg["SSS"] == agg["DES"] == 0.0
    assert sum(scoring.WEIGHTS.values()) == pytest.approx(1.0)
