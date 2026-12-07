"""The workbook spec and the Excel builder (app/workbook.py), without the database: each workbook is
read back from its XML, as Excel reads it, so the tests check the file the user gets."""

import json
from datetime import date
from io import BytesIO
from pathlib import Path
from typing import Any
from xml.etree import ElementTree
from zipfile import ZipFile

import pytest
from pydantic import ValidationError

from app.workbook import Workbook, build_workbook

# A workbook as the agent writes it: the arguments of the catalog tool documents_create_workbook.
EXAMPLE = Path(__file__).parent / "data" / "workbook.example.json"
MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
NS = {"m": MAIN}


def example() -> dict[str, Any]:
    return json.loads(EXAMPLE.read_text())


def build(spec: dict[str, Any]) -> Any:
    return build_workbook(Workbook.model_validate(spec), author="Anna Muster")


def part(content: bytes, name: str) -> ElementTree.Element:
    with ZipFile(BytesIO(content)) as archive:
        return ElementTree.fromstring(archive.read(name))  # noqa: S314 - the file this test made


def cells(content: bytes, sheet: int) -> dict[str | None, str]:
    """Each cell as Excel stores it: its text, its number, or "=formula -> stored result"."""
    shared = [
        item.findtext("m:t", default="", namespaces=NS)
        for item in part(content, "xl/sharedStrings.xml").findall("m:si", NS)
    ]
    found = {}
    for cell in part(content, f"xl/worksheets/sheet{sheet}.xml").iter(f"{{{MAIN}}}c"):
        formula, value = cell.findtext("m:f", namespaces=NS), cell.findtext("m:v", namespaces=NS)
        if formula is not None:
            found[cell.get("r")] = f"={formula} -> {value}"
        elif cell.get("t") == "s" and value is not None:
            found[cell.get("r")] = shared[int(value)]
        else:
            found[cell.get("r")] = value or ""
    return found


def number_format(content: bytes, sheet: int, ref: str) -> str | None:
    styles = part(content, "xl/styles.xml")
    codes = {
        item.get("numFmtId"): item.get("formatCode") for item in styles.findall("m:numFmts/m:numFmt", NS)
    }
    xfs = styles.findall("m:cellXfs/m:xf", NS)
    cell = part(content, f"xl/worksheets/sheet{sheet}.xml").find(f".//m:c[@r='{ref}']", NS)
    assert cell is not None, ref
    format_id = xfs[int(cell.get("s", "0"))].get("numFmtId", "0")
    return codes.get(format_id) or format_id


def test_each_sheet_is_an_excel_table() -> None:
    built = build(example())
    assert (built.sheets, built.rows, built.warnings) == (2, 5, [])

    first = cells(built.content, 1)
    assert [first[f"{column}1"] for column in "ABCDE"] == [
        "Region",
        "Clients",
        "NNM (CHF m)",
        "Growth",
        "Last review",
    ]
    assert [first[f"{column}3"] for column in "ABCD"] == ["Geneva", "860", "830.5", "0.031"]
    assert first["E2"] == str((date(2026, 10, 2) - date(1899, 12, 30)).days)  # a date: Excel's day number
    assert "E4" not in first  # null: an empty cell
    # The totals row sums the integer and number columns, with formulas; their result is stored
    # too, for previews that do not calculate.
    assert first["A5"] == "Total"
    assert first["B5"] == "=SUBTOTAL(109,[Clients]) -> 2510.0"
    assert first["C5"] == "=SUBTOTAL(109,[NNM (CHF m)]) -> 2490.5"
    assert first.get("D5") is None  # a percentage is not summed

    # Each column's number format, by its type.
    assert [number_format(built.content, 1, ref) for ref in ("B2", "C2", "D2", "E2")] == [
        "#,##0",
        "#,##0.00",
        "0.0%",
        "14",  # Excel's short date, in the reader's regional format
    ]

    table = part(built.content, "xl/tables/table1.xml")
    assert (table.get("ref"), table.get("totalsRowCount")) == ("A1:E5", "1")
    assert table.find("m:autoFilter", NS) is not None
    pane = part(built.content, "xl/worksheets/sheet1.xml").find(".//m:pane", NS)
    assert pane is not None
    assert (pane.get("ySplit"), pane.get("state")) == ("1", "frozen")  # the header stays in view

    core = part(built.content, "docProps/core.xml")
    assert core.findtext("{http://purl.org/dc/elements/1.1/}title") == "Q3 net new money"
    assert core.findtext("{http://purl.org/dc/elements/1.1/}creator") == "Anna Muster"


def test_text_never_becomes_a_formula() -> None:
    """Text from a conversation must not run in Excel."""
    second = cells(build(example()).content, 2)
    assert second["B3"] == '=HYPERLINK("https://example.com")'  # stored as text, no formula
    assert part(build(example()).content, "xl/tables/table2.xml").get("totalsRowCount") is None


def test_sheet_names_excel_accepts() -> None:
    spec = example()
    spec["sheets"][0]["name"] = "Clients/2026"
    spec["sheets"][1]["name"] = "clients_2026"
    built = build(spec)
    names = [sheet.get("name") for sheet in part(built.content, "xl/workbook.xml").iter(f"{{{MAIN}}}sheet")]
    assert names == ["Clients_2026", "clients_2026 (2)"]
    assert len(built.warnings) == 2


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (
            {"rows": [["Zurich", 1240, "1,250", 0.14, None]]},
            r"row 1, column 'NNM \(CHF m\)': '1,250' is not a number",
        ),
        ({"rows": [["Zurich", 1240, 1250, 0.14, "02.10.2026"]]}, r"'02.10.2026' is not a date as YYYY-MM-DD"),
        ({"rows": [["Zurich", 1240]]}, r"row 1 has 2 values for 5 columns"),
        ({"rows": [["Zurich", 1240, float("nan"), 0.14, None]]}, r"finite number"),
        ({"colour": "green"}, r"Extra inputs are not permitted"),
    ],
)
def test_the_spec_is_validated(change: dict[str, Any], message: str) -> None:
    spec = example()
    spec["sheets"][0] |= change
    with pytest.raises(ValidationError, match=message):
        Workbook.model_validate(spec)


def test_columns_need_their_own_names() -> None:
    spec = example()
    spec["sheets"][1]["columns"][1]["name"] = "topic"
    with pytest.raises(ValidationError, match="each column needs its own name"):
        Workbook.model_validate(spec)


def test_blank_cells_and_odd_text() -> None:
    """ "" is an empty cell in any column; control characters do not break the file."""
    spec = example()
    spec["sheets"][0]["rows"] = [["Odd\x07 text\x00", "", "", "", ""]]
    first = cells(build(spec).content, 1)
    assert first["A2"].startswith("Odd")
    assert "B2" not in first
