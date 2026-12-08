"""Excel workbooks for the user: the workbook spec (the body of POST /api/files/workbooks) and the
builder that makes the .xlsx with XlsxWriter.

The agent writes the data and says what each column holds; the builder formats it. Each sheet is
an Excel table (header, filter buttons, banded rows) whose header row stays in view. Each column
gets the number format of its type and a width that fits its content. An optional totals row sums
the integer and number columns with formulas. The agent writes no formula and no cell address.

Text is always written as text: a value that starts with "=" stays text, never a formula, so text
from a conversation cannot run in Excel.

What the agent may send is the catalog record's input_schema (sql/seed_catalog_documents.sql),
as for decks (app/presentation.py). tests/test_seed_catalog.py checks that the two fit.
"""

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from io import BytesIO
from typing import Annotated, Literal, Self

from pydantic import ConfigDict, Field, StringConstraints, model_validator
from xlsxwriter import Workbook as XlsxWorkbook

from app.presentation import OptionalShort, Short
from app.schemas import ApiModel

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

# Excel's number formats, by column type. 14 is Excel's own short date, which each reader sees in
# their regional format (07.12.2026 in Switzerland).
FORMATS: dict[str, str | int] = {"integer": "#,##0", "number": "#,##0.00", "percent": "0.0%", "date": 14}
SUMMED = ("integer", "number")
NUMBERS = ("integer", "number", "percent")

# Excel's rules for a sheet's name: at most 31 characters, none of these, each name once.
MAX_SHEET_NAME = 31
NOT_IN_SHEET_NAMES = re.compile(r"[\[\]:*?/\\]")


# ---- The workbook spec (the body of POST /api/files/workbooks) --------------------------------


class _Spec(ApiModel):
    # No NaN or Infinity (JSON as Python reads it allows them): Excel has no such number.
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


Value = Annotated[str, StringConstraints(max_length=1000)] | float | None


class Column(_Spec):
    name: Short = Field(description="The column's heading. Put a unit or currency in it: 'Amount (CHF)'.")
    type: Literal["text", "integer", "number", "percent", "date"] = Field(
        description="text; integer; number (2 decimals); percent (as a fraction: 0.125 for 12.5%); "
        "date (as YYYY-MM-DD)."
    )


class Sheet(_Spec):
    name: Short = Field(description="The sheet's tab: at most 31 characters.")
    columns: Annotated[list[Column], Field(min_length=1, max_length=30)]
    rows: Annotated[list[list[Value]], Field(min_length=1, max_length=500)] = Field(
        description="One list per row, one value per column, in the order of `columns`; "
        "null for an empty cell."
    )
    totals: bool = Field(default=False, description="A totals row that sums the integer and number columns.")

    @model_validator(mode="after")
    def _values_fit_the_columns(self) -> Self:
        names = [column.name.casefold() for column in self.columns]
        if len(set(names)) < len(names):
            raise ValueError("each column needs its own name")
        for number, row in enumerate(self.rows, start=1):
            if len(row) != len(self.columns):
                raise ValueError(f"row {number} has {len(row)} values for {len(self.columns)} columns")
            for column, value in zip(self.columns, row, strict=True):
                if value is None or value == "" or column.type == "text":
                    continue
                where = f"row {number}, column {column.name!r}"
                if column.type in NUMBERS and not isinstance(value, float):
                    raise ValueError(f"{where}: {value!r} is not a number; write numbers as numbers")
                if column.type == "date" and not (isinstance(value, str) and _is_date(value)):
                    raise ValueError(f"{where}: {value!r} is not a date as YYYY-MM-DD")
        return self


def _is_date(value: str) -> bool:
    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return True


class Workbook(_Spec):
    """A workbook: one Excel table per sheet."""

    title: Short = Field(description="What the workbook holds; its file name when file_name is null.")
    file_name: OptionalShort = Field(
        default=None, description="The file's name, without extension; the title when null."
    )
    sheets: Annotated[list[Sheet], Field(min_length=1, max_length=10)]


# ---- The builder --------------------------------------------------------------------------------


@dataclass
class Built:
    content: bytes
    sheets: int
    rows: int
    warnings: list[str] = field(default_factory=list)


def _sheet_names(sheets: list[Sheet]) -> tuple[list[str], list[str]]:
    """Names Excel accepts, each once; and a warning for each one that had to change."""
    names: list[str] = []
    warnings: list[str] = []
    for sheet in sheets:
        name = base = NOT_IN_SHEET_NAMES.sub("_", sheet.name).strip("'")[:MAX_SHEET_NAME].strip() or "Sheet"
        number = 2
        while name.casefold() in (taken.casefold() for taken in names):
            suffix = f" ({number})"
            name, number = f"{base[: MAX_SHEET_NAME - len(suffix)]}{suffix}", number + 1
        if name != sheet.name:
            warnings.append(
                f'Sheet "{sheet.name}" is named "{name}": Excel allows 31 characters, '
                "no []:*?/\\, each name once."
            )
        names.append(name)
    return names, warnings


def _width(column: Column, values: list[Value]) -> int:
    """About as wide as its longest value, or its heading and filter button; within bounds."""
    shown = [
        len(value) if isinstance(value, str) else len(f"{value:,.2f}")
        for value in values
        if value is not None
    ]
    return min(50, max(8, len(column.name) + 4, *shown) + 1)


def build_workbook(spec: Workbook, author: str = "") -> Built:
    """The workbook's bytes (.xlsx). `author` is who it is made for, shown in Excel's File > Info."""
    out = BytesIO()
    book = XlsxWorkbook(out, {"in_memory": True})
    book.set_properties({"title": spec.title, "author": author})
    formats = {
        kind: book.add_format({"num_format": number_format}) for kind, number_format in FORMATS.items()
    }
    names, warnings = _sheet_names(spec.sheets)

    for sheet, name in zip(spec.sheets, names, strict=True):
        worksheet = book.add_worksheet(name)
        for row_number, row in enumerate(sheet.rows, start=1):
            for column_number, (column, value) in enumerate(zip(sheet.columns, row, strict=True)):
                cell_format = formats.get(column.type)
                # Each value by its type: write() would make "=..." a formula.
                if isinstance(value, int | float):
                    worksheet.write_number(row_number, column_number, value, cell_format)
                elif not value:  # null or "": an empty cell
                    continue
                elif column.type == "date":
                    worksheet.write_datetime(
                        row_number, column_number, datetime.fromisoformat(value), cell_format
                    )
                else:
                    worksheet.write_string(row_number, column_number, value)

        table_columns: list[dict] = []
        for number, column in enumerate(sheet.columns):
            values = [row[number] for row in sheet.rows]
            options: dict = {"header": column.name, "format": formats.get(column.type)}
            if sheet.totals and column.type in SUMMED:
                # The sum is also stored, for viewers that do not calculate (previews).
                total = sum(value for value in values if isinstance(value, float))
                options |= {"total_function": "sum", "total_value": total}
            elif sheet.totals and number == 0:
                options["total_string"] = "Total"
            table_columns.append(options)
            worksheet.set_column(number, number, _width(column, values))
        last_row = len(sheet.rows) + (1 if sheet.totals else 0)
        worksheet.add_table(
            0,
            0,
            last_row,
            len(sheet.columns) - 1,
            {"columns": table_columns, "total_row": sheet.totals, "style": "Table Style Medium 2"},
        )
        worksheet.freeze_panes(1, 0)

    book.close()
    return Built(
        content=out.getvalue(),
        sheets=len(spec.sheets),
        rows=sum(len(sheet.rows) for sheet in spec.sheets),
        warnings=warnings,
    )
