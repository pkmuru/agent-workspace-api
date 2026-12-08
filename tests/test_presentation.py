"""The deck spec and the PowerPoint builder (app/presentation.py), without the database: each deck
is opened again with python-pptx, so the tests check the file the user gets."""

import json
from datetime import UTC, datetime, timedelta
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
from pptx import Presentation
from pptx.enum.chart import XL_CHART_TYPE
from pydantic import ValidationError

from app.presentation import TEMPLATE, Deck, build_presentation

# A deck as the agent writes it: the arguments of the catalog tool documents_create_presentation.
EXAMPLE = Path(__file__).parent / "data" / "presentation.example.json"


def example() -> dict[str, Any]:
    return json.loads(EXAMPLE.read_text())


def slide(layout: str, title: str, **fields: Any) -> dict[str, Any]:
    """A slide as the agent writes it: every field present, the unused ones null."""
    empty = dict.fromkeys(("bullets", "left", "right", "table", "chart", "notes"))
    return {"layout": layout, "title": title, **empty, **fields}


def bullets(*texts: str) -> list[dict[str, Any]]:
    return [{"text": text, "level": 0} for text in texts]


def deck_of(*slides: dict[str, Any], title: str = "Deck") -> dict[str, Any]:
    return {"title": title, "subtitle": None, "file_name": None, "slides": list(slides)}


def build(spec: dict[str, Any], template: Path | None = TEMPLATE) -> tuple[Any, list[str]]:
    """The deck opened again, and the warnings: on the template the API ships."""
    built = build_presentation(Deck.model_validate(spec), template=template)
    deck = Presentation(BytesIO(built.content))
    assert built.slides == len(deck.slides)
    return deck, built.warnings


def font_size(table: Any) -> float:
    return table.cell(1, 0).text_frame.paragraphs[0].runs[0].font.size.pt


def titles(deck: Any) -> list[str]:
    return [one.shapes.title.text for one in deck.slides]


def test_every_layout() -> None:
    spec = example()
    deck, warnings = build(spec)

    assert warnings == []
    assert titles(deck) == ["Q3 client review"] + [one["title"] for one in spec["slides"]]
    # The template's own layouts, found by name, on 16:9.
    assert [one.slide_layout.name for one in deck.slides] == [
        "Title Slide",
        "Section Header",
        "Title and Content",
        "Comparison",
        "Title and Content",
        "Title and Content",
        "Title and Content",
    ]
    assert round(deck.slide_width / deck.slide_height, 2) == 1.78
    title_slide, _, bullets_slide, two_column, table_slide, chart_slide, _ = deck.slides
    assert title_slide.placeholders[1].text_frame.text == "Wealth Management Switzerland"
    assert bullets_slide.notes_slide.notes_text_frame.text == "Source: the Q3 dashboard in this conversation."
    assert [(p.text, p.level) for p in bullets_slide.placeholders[1].text_frame.paragraphs] == [
        ("Zurich led with CHF 1.2 bn", 0),
        ("Mostly from two mandates", 1),
    ]
    texts = sorted(ph.text_frame.text for ph in two_column.placeholders if ph.placeholder_format.idx != 0)
    assert texts == ["Advisory", "Up 14%\nLower churn", "Up 3%"]

    table = next(shape for shape in table_slide.shapes if shape.has_table).table
    assert [[cell.text for cell in row.cells] for row in table.rows] == [
        ["Region", "NNM (CHF m)"],
        ["Zurich", "1,250"],
        ["Geneva", "830.5"],
        ["Basel", "410"],
    ]
    chart = next(shape for shape in chart_slide.shapes if shape.has_chart).chart
    assert chart.chart_type == XL_CHART_TYPE.COLUMN_CLUSTERED
    assert list(chart.plots[0].categories) == ["Q1", "Q2", "Q3"]
    assert list(chart.series[0].values) == [900, 1400, 2490.5]
    # The slide's title names the chart; one series is one colour; the values are on the bars.
    assert not chart.has_title
    assert not chart.plots[0].vary_by_categories
    assert chart.plots[0].has_data_labels
    assert chart.plots[0].data_labels.number_format == "#,##0.0"
    assert not chart.value_axis.visible

    # No empty placeholder is left to show "Click to add text" in PowerPoint.
    for number, one in enumerate(deck.slides, start=1):
        for placeholder in one.placeholders:
            assert placeholder.text_frame.text.strip(), f"slide {number}: empty {placeholder.name}"


def test_too_much_for_one_slide_continues_on_the_next() -> None:
    rows = [[f"Client {number}", number] for number in range(1, 16)]
    deck, warnings = build(
        deck_of(
            slide(
                "bullets",
                "Eight points",
                bullets=bullets(*(f"Point {n}" for n in range(1, 9))),
                notes="Once.",
            ),
            slide("table", "Fifteen clients", table={"columns": ["Client", "Score"], "rows": rows}),
            title="Pipeline",
        )
    )

    assert warnings == [
        '"Eight points": 8 bullets, continued on 1 more slide(s).',
        '"Fifteen clients": 15 rows, continued on 1 more slide(s).',
    ]
    assert titles(deck) == [
        "Pipeline",
        "Eight points",
        "Eight points (cont.)",
        "Fifteen clients",
        "Fifteen clients (cont.)",
    ]
    _, first, second, _, second_table = deck.slides
    assert len(first.placeholders[1].text_frame.paragraphs) == 6
    assert second.placeholders[1].text_frame.text == "Point 7\nPoint 8"
    assert not second.has_notes_slide  # the notes stay on the first part
    # The continued table repeats its header row.
    table = next(shape for shape in second_table.shapes if shape.has_table).table
    assert [cell.text for cell in table.rows[0].cells] == ["Client", "Score"]
    assert len(table.rows) == 1 + 15 - 12
    # Fewer rows, larger text.
    first_table = next(shape for shape in deck.slides[3].shapes if shape.has_table).table
    assert (font_size(first_table), font_size(table)) == (14, 18)


def test_long_bullets_continue_too() -> None:
    """Few bullets can still be too much text for one slide."""
    deck, warnings = build(
        deck_of(slide("bullets", "Long", bullets=bullets("a" * 400, "b" * 400, "c" * 100)))
    )
    assert titles(deck) == ["Deck", "Long", "Long (cont.)"]
    assert deck.slides[2].placeholders[1].text_frame.text == "b" * 400 + "\n" + "c" * 100
    assert warnings == ['"Long": 3 bullets, continued on 1 more slide(s).']


def test_table_columns_are_as_wide_as_their_text() -> None:
    table = {"columns": ["Client", "Score"], "rows": [["Pension fund of the canton of Zurich", 7]]}
    deck, _ = build(deck_of(slide("table", "Clients", table=table)))
    name, score = next(shape for shape in deck.slides[1].shapes if shape.has_table).table.columns
    assert name.width > 3 * score.width


def test_the_file_is_the_users() -> None:
    """File > Info in PowerPoint: the deck's title and its user, made now; not the template's."""
    built = build_presentation(Deck.model_validate(example()), author="Anna Muster", template=None)
    properties = Presentation(BytesIO(built.content)).core_properties
    assert (properties.title, properties.author, properties.last_modified_by, properties.revision) == (
        "Q3 client review",
        "Anna Muster",
        "Anna Muster",
        1,
    )
    assert properties.created is not None
    assert abs(datetime.now(UTC).replace(tzinfo=None) - properties.created) < timedelta(minutes=1)


def test_a_pie_shows_one_series() -> None:
    chart = {
        "kind": "pie",
        "categories": ["Equities", "Bonds"],
        "series": [{"name": "Share", "values": [60, 40]}, {"name": "Last year", "values": [55, 45]}],
    }
    deck, warnings = build(deck_of(slide("chart", "Mostly equities", chart=chart)))
    assert warnings == ['"Mostly equities": a pie shows one series; only "Share" is drawn.']
    drawn = next(shape for shape in deck.slides[1].shapes if shape.has_chart).chart
    assert drawn.chart_type == XL_CHART_TYPE.PIE
    assert [series.name for series in drawn.series] == ["Share"]


@pytest.mark.parametrize(
    ("bad_slide", "message"),
    [
        (slide("bullets", "No points"), r"a bullets slide needs bullets"),
        (slide("two_column", "One side", left={"heading": None, "bullets": bullets("a")}), r"needs right"),
        (
            slide(
                "chart",
                "Mismatch",
                chart={"kind": "line", "categories": ["a", "b"], "series": [{"name": "x", "values": [1]}]},
            ),
            r"series 'x' has 1 values for 2 categories",
        ),
        (
            slide(
                "chart",
                "Negative",
                chart={"kind": "pie", "categories": ["a"], "series": [{"name": "x", "values": [-1]}]},
            ),
            r"a pie cannot show negative values",
        ),
        (
            slide("table", "Ragged", table={"columns": ["a", "b"], "rows": [["x"]]}),
            r"row 1 has 1 values for 2 columns",
        ),
        (slide("bullets", "  ", bullets=bullets("a")), r"at least 1 character"),
        (slide("bullets", "Too long", bullets=bullets("x" * 501)), r"at most 500 characters"),
        ({**slide("section", "Extra"), "colour": "red"}, r"Extra inputs are not permitted"),
        (
            slide(
                "chart",
                "Not a number",
                chart={
                    "kind": "bar",
                    "categories": ["a"],
                    "series": [{"name": "x", "values": [float("nan")]}],
                },
            ),
            r"finite number",
        ),
        (
            slide(
                "two_column",
                "Too much for half a slide",
                left={"heading": None, "bullets": bullets(*"abcdefg")},
                right={"heading": None, "bullets": bullets("x")},
            ),
            r"at most 6 items",
        ),
    ],
)
def test_the_spec_is_validated(bad_slide: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        Deck.model_validate(deck_of(bad_slide))


def test_blank_optional_text_is_none() -> None:
    """An agent may send "" where it means "none": no empty subtitle, heading or notes."""
    spec = deck_of(
        slide(
            "two_column",
            "Sides",
            left={"heading": " ", "bullets": bullets("a")},
            right={"heading": "Right", "bullets": bullets("b")},
            notes="",
        )
    )
    spec["subtitle"] = ""
    deck = Deck.model_validate(spec)
    assert deck.subtitle is None
    assert deck.slides[0].left is not None
    assert deck.slides[0].left.heading is None
    assert deck.slides[0].notes is None


def test_the_body_is_camel_case() -> None:
    """The API's own JSON names (fileName), as the catalog record sends them; the snake_case
    names are accepted too, as for every body of the API."""
    spec = deck_of(slide("section", "S"))
    del spec["file_name"]
    assert Deck.model_validate({**spec, "fileName": "Plan"}).file_name == "Plan"
    assert Deck.model_validate({**spec, "file_name": "Plan"}).file_name == "Plan"


def test_template_sample_slides_are_dropped(tmp_path: Path) -> None:
    """A corporate template may ship with example slides: the deck starts without them."""
    template = Presentation()
    for _ in range(2):
        template.slides.add_slide(template.slide_layouts[1]).shapes.title.text = "Example"
    template.save(str(tmp_path / "template.pptx"))

    deck, _ = build(
        deck_of(slide("bullets", "Only slide", bullets=bullets("a"))), template=tmp_path / "template.pptx"
    )
    assert titles(deck) == ["Deck", "Only slide"]


def test_control_characters_do_not_break_the_file() -> None:
    spec = deck_of(
        slide("bullets", "Odd\x00 text\x1b", bullets=bullets("line one\nline two\x07")), title="Deck\x0c"
    )
    deck, _ = build(spec)
    assert titles(deck) == ["Deck", "Odd text"]
    assert deck.slides[1].placeholders[1].text_frame.text == "line one\vline two"
