import json
from pathlib import Path

import pytest

import app.services.ingest as ig
from make_demo_files import make


@pytest.fixture(scope="module")
def files(tmp_path_factory):
    d = tmp_path_factory.mktemp("demo")
    make(str(d))
    return d


def _types(cand):
    return {c.name: c.pg_type for c in ig.infer_schema(cand.df)}


def test_csv_messy(files):
    (c,) = ig.read_upload("students.csv", (files / "students.csv").read_bytes())
    assert list(c.df.columns) == ["roll_no", "student_name", "city", "marks", "fee_paid", "joined_on", "phone", "active"]
    assert len(c.df) == 6                      # blank line dropped
    t = _types(c)
    assert t["roll_no"] == "text"              # leading zeros kept
    assert t["marks"] == "integer"             # N/A treated as null
    assert t["fee_paid"] == "integer"          # rupee symbol and Indian grouping handled
    assert t["joined_on"] == "date"
    assert t["phone"] == "text"
    assert t["active"] == "boolean"
    pv = ig.build_preview(c)
    assert pv["row_count"] == 6 and pv["columns"][3]["type"] == "integer" and len(pv["sample_rows"]) == 6
    typed = ig.to_typed_frame(c.df, ig.infer_schema(c.df))
    assert typed["fee_paid"].tolist()[4] == 105000
    assert str(typed["joined_on"].tolist()[0]) == "2024-08-15"   # dd/mm read correctly
    assert typed["marks"].tolist()[2] is None


def test_xlsx_two_sheets(files):
    cands = ig.read_upload("sales_q3.xlsx", (files / "sales_q3.xlsx").read_bytes())
    assert [c.source for c in cands] == ["xlsx:Orders", "xlsx:Targets"]
    assert cands[0].name == "sales_q3_orders" and cands[1].name == "sales_q3_targets"
    t = _types(cands[0])
    assert t["order_id"] == "integer" and t["amount"] == "numeric" and t["order_date"] == "date"
    assert len(cands[0].df) == 40
    assert _types(cands[1]) == {"region": "text", "target": "integer"}


def test_pdf_table_merged_across_pages(files):
    (c,) = ig.read_upload("invoice_report.pdf", (files / "invoice_report.pdf").read_bytes())
    assert list(c.df.columns) == ["item", "qty", "unit_price", "total"]
    assert len(c.df) == 60                      # repeated header row removed
    t = _types(c)
    assert t["qty"] == "integer" and t["unit_price"] == "numeric"


def test_tsv_paste_is_direct(files):
    c = ig.text_to_candidate((files / "paste_tsv.txt").read_text())
    assert c is not None and len(c.df) == 3 and list(c.df.columns) == ["name", "score", "city"]
    assert _types(c)["score"] == "integer"


def test_prose_goes_to_llm(files):
    assert ig.text_to_candidate((files / "notes.txt").read_text()) is None


def test_llm_output_parsing():
    raw = '```json\n{"table_name": "Sales Notes", "columns": ["buyer", "item", "price", "city"], "rows": [["Ravi","shirt","1500","Pune"],["Priya","jeans","2400","Mumbai"],["Amit","jacket",null]]}\n```'
    c = ig.parse_llm_table(raw)
    assert c.name == "sales_notes" and len(c.df) == 3 and c.df.iloc[2]["city"] is None
    assert _types(c)["price"] == "integer"
    assert any("AI" in w for w in c.warnings)
    for bad in ["", "no json here", '{"columns": [], "rows": []}', '{"columns": ["a"], "rows": "x"}']:
        with pytest.raises(ig.IngestError):
            ig.parse_llm_table(bad)
    with pytest.raises(ig.IngestError):
        ig.parse_llm_table(json.dumps({"columns": ["a"], "rows": [["x"]] * 501}))


def test_identifier_sanitising():
    ids = ig.unique_identifiers(["Order", "order", "User ID", "नाम", "", "2024 Sales", "a" * 80, "pg_stat", "_qs_id", "Name", "name "])
    assert ids[0] == "order_" and ids[1] == "order__" or ids[1].startswith("order")
    assert len(set(ids)) == len(ids)
    for i in ids:
        assert i.replace("_", "").isalnum() and i == i.lower() and not i[0].isdigit() and len(i) <= 52
        assert not i.startswith(("pg_", "_qs", "_trash"))


def test_limits_and_bad_inputs(tmp_path):
    with pytest.raises(ig.IngestError):
        ig.read_upload("x.csv", b"")
    with pytest.raises(ig.IngestError):
        ig.read_upload("x.csv", b"a,b\n" + b"1,2\n" * (ig.MAX_ROWS + 5))
    with pytest.raises(ig.IngestError):
        ig.read_upload("x.exe", b"MZ....")
    with pytest.raises(ig.IngestError):
        ig.read_upload("x.csv", b"%PDF-1.4 fake")        # content does not match extension
    with pytest.raises(ig.IngestError):
        ig.read_upload("x.xlsx", b"PK not really a zip")
    with pytest.raises(ig.IngestError):
        ig.read_upload("big.csv", b"a" * (ig.MAX_BYTES + 1))
    with pytest.raises(ig.IngestError):
        ig.read_upload("wide.csv", (",".join(f"c{i}" for i in range(80)) + "\n" + ",".join("1" for _ in range(80))).encode())
    with pytest.raises(ig.IngestError):
        ig.read_upload("h.csv", b"a,b,c\n")                # header only


def test_type_edge_cases():
    import pandas as pd
    df = pd.DataFrame({
        "zip_code": ["400001", "411001"],
        "ids": ["007", "010"],
        "money": ["$1,200.50", "99"],
        "big": ["12345678901", "5"],
        "tsz": ["2026-01-05 10:30:00", "2026-01-06T11:00:00Z"],
        "iso": ["2026-01-05", "2026-02-10"],
        "mon": ["5 Dec 2026", "6 Jan 2027"],
        "amb": ["01/02/2026", "03/04/2026"],
        "us": ["12/25/2026", "01/31/2026"],
        "mixed": ["2026-01-05", "hello"],
        "yn": ["Yes", "no"],
        "zero_one": ["0", "1"],
        "nums_as_text": ["12abc", "5"],
    }, dtype=object)
    t = {c.name: c for c in ig.infer_schema(df)}
    assert t["zip_code"].pg_type == "text" and t["ids"].pg_type == "text"
    assert t["money"].pg_type == "numeric" and t["big"].pg_type == "bigint"
    assert t["tsz"].pg_type == "timestamp" and t["iso"].pg_type == "date" and t["mon"].pg_type == "date"
    assert t["amb"].pg_type == "date" and t["amb"].warnings           # warned about DD/MM assumption
    assert t["us"].pg_type == "date"
    typed = ig.to_typed_frame(df, list(t.values()))
    assert str(typed["amb"][0]) == "2026-02-01"                       # DD/MM assumption
    assert str(typed["us"][0]) == "2026-12-25"                        # MM/DD detected from 25
    assert t["mixed"].pg_type == "text" and t["yn"].pg_type == "boolean"
    assert t["zero_one"].pg_type == "integer" and t["nums_as_text"].pg_type == "text"
