"""逐页回查两份已核导出。锚点来自公开年报版面，独立于生产映射和抽取器。

这些测试只约束这两份 PDF 的具体排版。列顺序和空行是已知的，不能推及其他年报。
合并范围两项的导出页码是章节起点，部分勾选框在后续页，需单独定位。
"""

import hashlib
import re
from pathlib import Path

import pdfplumber
import pytest
import yaml


DATA = Path(__file__).resolve().parents[1] / "data"
REPORTS = [("600309_2019", 213), ("600519_2023", 143)]
# 行首文字（跨行时分别列明两份年报的首段）、万华 2019 页、茅台 2023 页。页码从 1 开始。
ROWS = {
    "bs.accounts_payable": ("应付账款", 72, 60),
    "bs.accounts_receivable": ("应收账款", 71, 59),
    "bs.bonds_payable": ("应付债券", 72, 60),
    "bs.inventory": ("存货", 71, 59),
    "bs.lease_liabilities": ("租赁负债", 72, 60),
    "bs.long_term_borrowings": ("长期借款", 72, 60),
    "bs.minority_interests": ("少数股东权益", 73, 61),
    "bs.non_current_liabilities_due_within_one_year": ("一年内到期的非流动负债", 72, 60),
    "bs.short_term_borrowings": ("短期借款", 72, 59),
    "bs.total_assets": ("资产总计", 72, 59),
    "bs.total_current_assets": ("流动资产合计", 71, 59),
    "bs.total_current_liabilities_period_end": ("流动负债合计", 72, 60),
    "bs.total_equity": (("所有者权益（或股东权益）", "所有者权益（或股东权"), 73, 61),
    "bs.total_liabilities": ("负债合计", 72, 60),
    "bs.trading_financial_liabilities": ("交易性金融负债", 72, 59),
    "cfs.cash_paid_for_fixed_intangible_and_other_long_term_assets": (("购建固定资产、无形资产和其他长期", "购建固定资产、无形资产和其他长"), 79, 67),
    "cfs.net_cash_flow_from_operating_activities": ("经营活动产生的现金流量净额", 79, 67),
    "is.administrative_expense": ("管理费用", 75, 63),
    "is.financial_expense": ("财务费用", 75, 63),
    "is.net_profit": (("五、净利润（净亏损以“－”号填列）", "五、净利润（净亏损以“－”号填"), 76, 64),
    "is.net_profit_attributable_to_parent": (("1.归属于母公司股东的净利润（净亏", "1.归属于母公司股东的净利润"), 76, 64),
    "is.operating_cost": ("其中：营业成本", 75, 63),
    "is.operating_revenue_current": ("其中：营业收入", 75, 63),
    "is.operating_revenue_prior_as_presented": ("其中：营业收入", 75, 63),
    "is.selling_expense": ("销售费用", 75, 63),
}
PRIOR = "is.operating_revenue_prior_as_presented"
NOTES = {
    "notes.business_combination_type": (None, 169, 120),
    "notes.consolidation_scope_change": (None, 169, 120),
    "notes.restatement_flag": ("调整后", 6, 5),
}


@pytest.mark.parametrize(("name", "count"), REPORTS)
def test_every_exported_field_has_the_expected_page_and_column(name, count):
    doc = yaml.safe_load((DATA / "extracted" / f"{name}.yaml").read_bytes())
    row, = doc["rows"]
    anchors = ROWS | NOTES
    assert doc["provenance"].keys() == anchors.keys() == row.keys() - {"stock_code", "fiscal_year"}
    empty = {"bs.bonds_payable", "bs.trading_financial_liabilities"}
    if name == "600309_2019":
        empty.add("bs.lease_liabilities")
    else:
        empty.update({"bs.short_term_borrowings", "bs.long_term_borrowings"})
    for key, info in doc["provenance"].items():
        header, wanhua, moutai = anchors[key]
        if key in ROWS:
            year = row["fiscal_year"] - int(key == PRIOR)
            header = f"{year}年12月31日" if key.startswith("bs.") else f"{year}年度"
        assert info["column_header"] == header, key
        assert type(info["page"]) is int and 1 <= info["page"] <= count, key
        assert info["page"] == (wanhua if name == "600309_2019" else moutai), key
        assert info["cell_state"] == ("EMPTY_CELL" if key in empty else "VALUE_PRESENT"), key
        if key in empty:
            assert row[key] == "0.00"


@pytest.mark.parametrize(("text", "value", "column", "found"), [
    ("财务费用 七64 -1,020.19 240.30", "-1020.19", 0, True),
    ("财务费用\n-1,020.19 240.30", "240.30", 1, True),
    ("财务费用：\n利息支出 20.19\n财务费用 40.10", "40.10", 0, True),
    ("财务费用 33 -1,020.19 240.30", "1020.19", 0, False),
    ("财务费用 33 -1,020.19 240.30", "240.30", 0, False),
    ("财务费用 33 -1,020.19 240.30", "20.19", 0, False),
    ("财务费用\n其他费用 1,020.19", "1020.19", 0, False),
    ("其他财务费用 1,020.19", "1020.19", 0, False),
    ("财务费用说明 1,020.19", "1020.19", 0, False),
    ("财务费用\n其他费用 0.00", None, 0, True),
    ("财务费用 0.00", None, 0, False),
    ("财务费用\n1,020.19", None, 0, False),
])
def test_amount_needs_its_row_sign_and_period(text, value, column, found):
    assert _matches_row(text, "财务费用", value, column) == found


def _matches_row(text, label, value, column):
    # 这两份报表金额均带两位小数，整数是附注索引。长标题可能跨行，金额独占下一行。
    lines = text.replace(",", "").splitlines()
    for i, line in enumerate(lines):
        tokens = line.split()
        if not tokens or tokens[0] != label:
            continue
        if i + 1 < len(lines) and re.match(r"^-?\d+\.\d{2}(?:\s|$)", lines[i + 1]):
            tokens.extend(lines[i + 1].split())
        if value is None:
            return tokens == [label]
        amounts = [t for t in tokens if re.fullmatch(r"-?\d+\.\d{2}", t)]
        return len(amounts) > column and amounts[column] == value
    return False


@pytest.mark.parametrize(("name", "count"), REPORTS)
def test_relocate_values_empty_rows_and_notes_in_local_pdf(name, count):
    path = DATA / "raw" / f"{name}.pdf"
    if not path.exists():
        pytest.skip(f"未提供本地年报：{path.name}")
    doc = yaml.safe_load((DATA / "extracted" / f"{name}.yaml").read_bytes())
    row, = doc["rows"]
    provenance = doc["provenance"]
    with path.open("rb") as source:
        assert hashlib.file_digest(source, "sha256").hexdigest() == doc["meta"]["source_pdf_sha256"]
        source.seek(0)
        with pdfplumber.open(source) as pdf:
            assert len(pdf.pages) == count
            # 合并范围两份分别续至万华第 173 页和茅台第 121 页。
            extra = {171, 173} if name == "600309_2019" else {121}
            pages = {info["page"] for info in provenance.values()} | extra
            text = {n: pdf.pages[n - 1].extract_text() for n in pages}

    for key, (label, _, _) in ROWS.items():
        info = provenance[key]
        if isinstance(label, tuple):
            label = label[0] if name == "600309_2019" else label[1]
        value = None if info["cell_state"] == "EMPTY_CELL" else row[key]
        assert _matches_row(text[info["page"]], label, value, int(key == PRIOR)), (key, info)
    restated = text[provenance["notes.restatement_flag"]["page"]]
    assert row["notes.restatement_flag"] is True and "调整后 调整前" in restated
    assert _matches_row(restated, "营业收入", row[PRIOR], 1)
    for key in ("notes.consolidation_scope_change", "notes.business_combination_type"):
        assert "合并范围的变更" in text[provenance[key]["page"]]
    scope = text[173 if name == "600309_2019" else 121]
    assert row["notes.consolidation_scope_change"] is True
    assert re.search(r"其他原因的合并范围变动\n说明[^\n]*\n√适用 □不适用", scope)
    if name == "600309_2019":
        assert "1. 非同一控制下企业合并\n√适用 □不适用" in text[169]
        assert "2. 同一控制下企业合并\n√适用 □不适用" in text[171]
        assert "3. 反向购买\n□适用 √不适用" in text[173]
        assert sorted(row["notes.business_combination_type"]) == [
            "COMMON_CONTROL_COMBINATION", "NON_COMMON_CONTROL_COMBINATION",
        ]
    else:
        for label in ("1、 非同一控制下企业合并", "2、 同一控制下企业合并", "3、 反向购买"):
            assert f"{label}\n□适用 √不适用" in text[120]
        assert row["notes.business_combination_type"] == []
