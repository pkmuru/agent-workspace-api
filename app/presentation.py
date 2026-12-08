"""PowerPoint decks from a deck spec: the agent writes what the deck says, this lays it out.

POST /api/files/presentations takes a Deck and keeps the file it makes for the caller
(app/api/routes/files.py). The catalog tool documents_create_presentation calls it with the
agent's arguments as the body.

The agent never sets a font, a colour or a position. Every slide is a layout of the template
(app/templates/presentation.pptx, else python-pptx's own), filled in through the layout's
placeholders, so the corporate template decides the look. Tables and charts are native
PowerPoint objects (editable), placed in the box of the layout's content placeholder.

Too much for one slide is split, not shrunk: more than MAX_BULLETS bullets (or MAX_SLIDE_TEXT
characters of them) or MAX_TABLE_ROWS rows continue on a "(cont.)" slide, and `warnings` says so,
for the agent to tell the user. PowerPoint shrinks text to fit only once someone edits it, so the
split is what keeps a slide readable.

What the agent may send is the catalog record's input_schema (sql/seed_catalog_documents.sql):
the same fields, every one required (optional ones null) and no string length limits, as OpenAI's
strict function calling needs. These models add the limits an API needs.
tests/test_seed_catalog.py checks that a deck the record allows is one this accepts.
"""

import unicodedata
from dataclasses import dataclass, field
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from typing import Annotated, Any, Literal, Self

from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_CHART_TYPE, XL_LABEL_POSITION, XL_LEGEND_POSITION, XL_TICK_MARK
from pptx.enum.shapes import PP_PLACEHOLDER
from pptx.enum.text import PP_ALIGN
from pptx.util import Inches, Pt
from pydantic import BeforeValidator, ConfigDict, Field, StringConstraints, model_validator

from app.schemas import ApiModel

PPTX = "application/vnd.openxmlformats-officedocument.presentationml.presentation"

# The template: a neutral default (16:9, a theme, styled layouts) until the corporate master
# replaces it. Its layouts must carry PowerPoint's default names (see LAYOUTS).
TEMPLATE = Path(__file__).parent / "templates" / "presentation.pptx"

MAX_BULLETS = 6
MAX_SLIDE_TEXT = 600  # characters of bullets on one slide: about what a 16:9 body holds at 20 pt
MAX_COLUMN_BULLETS = 6  # a two-column side is not continued: it holds what fits
MAX_TABLE_ROWS = 12

# The template's layouts, by the names PowerPoint gives them; the first one found is used.
LAYOUTS: dict[str, tuple[str, ...]] = {
    "title": ("Title Slide",),
    "section": ("Section Header",),
    "content": ("Title and Content",),
    "two_column": ("Comparison", "Two Content"),
}

TITLES = (PP_PLACEHOLDER.TITLE, PP_PLACEHOLDER.CENTER_TITLE)


# ---- The deck spec (the body of POST /api/files/presentations) ---------------------------------


def _blank_is_none(value: object) -> object:
    return None if isinstance(value, str) and not value.strip() else value


# Text on a slide: trimmed and never empty. The limits keep a request small, not a slide tidy:
# the agent is asked for far less (the descriptions), and too many bullets or rows continue.
Short = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Line = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
Notes = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=5000)]
Cell = Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)]
# Optional text: blank is the same as null.
OptionalShort = Annotated[Short | None, BeforeValidator(_blank_is_none)]
OptionalNotes = Annotated[Notes | None, BeforeValidator(_blank_is_none)]


class _Spec(ApiModel):
    # No NaN or Infinity (JSON as Python reads it allows them): no chart or cell can show them.
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Bullet(_Spec):
    text: Line = Field(description="One point, at most about 12 words.")
    level: Literal[0, 1] = Field(description="0 for a point; 1 for a sub-point of the point before it.")


class Column(_Spec):
    heading: OptionalShort = Field(
        default=None, description="The column's heading, e.g. 'Before' or 'Option A'; null for none."
    )
    bullets: Annotated[list[Bullet], Field(min_length=1, max_length=MAX_COLUMN_BULLETS)]


class Table(_Spec):
    columns: Annotated[list[Short], Field(min_length=1, max_length=8)] = Field(
        description="The column headings. Put a unit in the heading ('Amount (CHF)'), not in every cell."
    )
    rows: Annotated[list[list[Cell | float]], Field(min_length=1, max_length=60)] = Field(
        description="One list per row, one value per column, in the order of `columns`. Numbers as numbers."
    )

    @model_validator(mode="after")
    def _rows_fit_the_columns(self) -> Self:
        for number, row in enumerate(self.rows, start=1):
            if len(row) != len(self.columns):
                raise ValueError(f"row {number} has {len(row)} values for {len(self.columns)} columns")
        return self


class Series(_Spec):
    name: Short = Field(description="What the values are, shown in the legend.")
    values: Annotated[list[float], Field(min_length=1, max_length=24)] = Field(
        description="One number per category, in the order of `categories`."
    )


class Chart(_Spec):
    kind: Literal["bar", "line", "pie"] = Field(
        description="bar: compare categories; line: a change over time; pie: shares of a whole."
    )
    categories: Annotated[list[Short], Field(min_length=1, max_length=24)] = Field(
        description="The x axis (or the pie's slices), e.g. quarters or regions."
    )
    series: Annotated[list[Series], Field(min_length=1, max_length=8)]

    @model_validator(mode="after")
    def _series_fit_the_categories(self) -> Self:
        for series in self.series:
            if len(series.values) != len(self.categories):
                raise ValueError(
                    f"series {series.name!r} has {len(series.values)} values "
                    f"for {len(self.categories)} categories"
                )
        if self.kind == "pie" and any(value < 0 for value in self.series[0].values):
            raise ValueError("a pie cannot show negative values; use a bar chart")
        return self


Layout = Literal["section", "bullets", "two_column", "table", "chart", "closing"]

# What each layout needs; the other fields are null.
NEEDS: dict[str, tuple[str, ...]] = {
    "section": (),
    "bullets": ("bullets",),
    "two_column": ("left", "right"),
    "table": ("table",),
    "chart": ("chart",),
    "closing": ("bullets",),
}


class Slide(_Spec):
    layout: Layout = Field(
        description="section: a divider. bullets: points that make one message. two_column: a "
        "comparison (left, right). table: rows of data. chart: numbers. closing: the summary or "
        "next steps, as the last slide."
    )
    title: Short = Field(description="The slide's message as a short sentence.")
    bullets: Annotated[list[Bullet], Field(min_length=1, max_length=30)] | None = Field(
        default=None, description="For bullets and closing; more than fit continue on another slide."
    )
    left: Column | None = Field(default=None, description="For two_column: the left side.")
    right: Column | None = Field(default=None, description="For two_column: the right side.")
    table: Table | None = Field(default=None, description="For table; more than 12 rows continue.")
    chart: Chart | None = Field(default=None, description="For chart.")
    notes: OptionalNotes = Field(default=None, description="Speaker notes: detail, sources, explanations.")

    @model_validator(mode="after")
    def _has_what_its_layout_needs(self) -> Self:
        missing = [name for name in NEEDS[self.layout] if getattr(self, name) is None]
        if missing:
            raise ValueError(f"a {self.layout} slide needs {' and '.join(missing)}")
        return self


class Deck(_Spec):
    """A deck: a title slide from `title` and `subtitle`, then `slides`."""

    title: Short = Field(description="The deck's title, on its title slide.")
    subtitle: OptionalShort = Field(default=None, description="A line under the title.")
    file_name: OptionalShort = Field(
        default=None, description="The file's name, without extension; the title when null."
    )
    slides: Annotated[list[Slide], Field(min_length=1, max_length=30)]


# ---- The builder --------------------------------------------------------------------------------


@dataclass
class Built:
    content: bytes
    slides: int
    warnings: list[str] = field(default_factory=list)


def _clean(text: str) -> str:
    """Text PowerPoint (XML) accepts: no control characters; a line break stays one."""
    text = text.replace("\r\n", "\n").replace("\n", "\v")
    return "".join(c for c in text if c == "\v" or c == "\t" or not unicodedata.category(c).startswith("C"))


def _cell(value: str | float) -> str:
    if isinstance(value, str):
        return _clean(value)
    return f"{int(value):,}" if float(value).is_integer() else f"{value:,}"


class _Builder:
    def __init__(self, template: Path | None):
        self.prs = Presentation(str(template)) if template and template.is_file() else Presentation()
        self._remove_template_slides()
        self.width = int(self.prs.slide_width or Inches(10))
        self.height = int(self.prs.slide_height or Inches(7.5))
        self.warnings: list[str] = []

    def _remove_template_slides(self) -> None:
        """A template may come with sample slides; the deck starts empty."""
        slide_ids = self.prs.slides._sldIdLst  # python-pptx has no API to delete a slide
        for slide_id in list(slide_ids):
            self.prs.part.drop_rel(slide_id.rId)
            slide_ids.remove(slide_id)

    def layout(self, kind: str) -> Any:
        by_name = {layout.name.lower(): layout for layout in self.prs.slide_layouts}
        for name in LAYOUTS[kind]:
            if name.lower() in by_name:
                return by_name[name.lower()]
        if kind != "content":
            return self.layout("content")
        # A template without the default names: the first layout with a title and a body.
        for layout in self.prs.slide_layouts:
            types = {ph.placeholder_format.type for ph in layout.placeholders}
            if types & set(TITLES) and len(types - set(TITLES)) > 0:
                return layout
        return self.prs.slide_layouts[0]

    def add(self, kind: str, title: str, notes: str | None) -> tuple[Any, list[Any]]:
        """A new slide of that layout with its title set; returns it and its other placeholders,
        left to right, then top to bottom."""
        slide = self.prs.slides.add_slide(self.layout(kind))
        if slide.shapes.title is not None:
            slide.shapes.title.text = _clean(title)
        if notes:
            slide.notes_slide.notes_text_frame.text = _clean(notes)
        others = [ph for ph in slide.placeholders if ph.placeholder_format.type not in TITLES]
        return slide, sorted(others, key=lambda ph: (ph.left or 0, ph.top or 0))

    def save(self) -> bytes:
        out = BytesIO()
        self.prs.save(out)
        return out.getvalue()


def _remove(*placeholders: Any) -> None:
    """An empty placeholder shows "Click to add text" in PowerPoint: take it off the slide."""
    for placeholder in placeholders:
        placeholder.element.getparent().remove(placeholder.element)


def _largest(placeholders: list[Any]) -> Any:
    """The layout's main placeholder: the largest. A template may add small ones, e.g. a source line."""
    return max(placeholders, key=lambda ph: (ph.width or 0) * (ph.height or 0))


def _write_bullets(placeholder: Any, bullets: list[Bullet], heading: str | None = None) -> None:
    frame = placeholder.text_frame
    frame.clear()
    paragraphs = [(heading, 0, True)] if heading else []
    paragraphs += [(bullet.text, bullet.level, False) for bullet in bullets]
    for index, (text, level, bold) in enumerate(paragraphs):
        paragraph = frame.paragraphs[0] if index == 0 else frame.add_paragraph()
        paragraph.text = _clean(text)
        paragraph.level = level
        if bold:
            paragraph.runs[0].font.bold = True


def _chunks[T](items: list[T], size: int) -> list[list[T]]:
    return [items[start : start + size] for start in range(0, len(items), size)]


def _titles(title: str, parts: int) -> list[str]:
    return [title] + [f"{title} (cont.)"] * (parts - 1)


def _bullet_parts(bullets: list[Bullet]) -> list[list[Bullet]]:
    """The bullets in slides' worth: at most MAX_BULLETS, and MAX_SLIDE_TEXT characters, a slide."""
    parts: list[list[Bullet]] = [[]]
    for bullet in bullets:
        part = parts[-1]
        if part and (
            len(part) == MAX_BULLETS or sum(len(b.text) for b in part) + len(bullet.text) > MAX_SLIDE_TEXT
        ):
            parts.append(part := [])
        part.append(bullet)
    return parts


def _bullets_slides(deck: _Builder, title: str, notes: str | None, bullets: list[Bullet]) -> None:
    parts = _bullet_parts(bullets)
    if len(parts) > 1:
        deck.warnings.append(
            f'"{title}": {len(bullets)} bullets, continued on {len(parts) - 1} more slide(s).'
        )
    for index, (part_title, part) in enumerate(zip(_titles(title, len(parts)), parts, strict=True)):
        _, body = deck.add("content", part_title, notes if index == 0 else None)
        if body:
            main = _largest(body)
            _write_bullets(main, part)
            _remove(*(ph for ph in body if ph is not main))


class TemplateError(ValueError):
    """The template cannot lay out what was asked; the message says what to use instead."""


def _two_column_slide(deck: _Builder, title: str, notes: str | None, left: Column, right: Column) -> None:
    _, placeholders = deck.add("two_column", title, notes)
    middle = deck.width // 2
    sides = (
        [ph for ph in placeholders if (ph.left or 0) < middle],
        [ph for ph in placeholders if (ph.left or 0) >= middle],
    )
    if not all(sides):
        raise TemplateError("The template has no two-column layout: write this slide as bullets instead.")
    for column, side in zip((left, right), sides, strict=True):
        side = sorted(side, key=lambda ph: ph.top or 0)
        if len(side) >= 2:  # Comparison: a heading above a body
            heading, body, rest = side[0], side[1], side[2:]
            if column.heading:
                heading.text_frame.text = _clean(column.heading)
            else:
                _remove(heading)
            _write_bullets(body, column.bullets)
            _remove(*rest)
        else:  # Two Content: the heading becomes the first, bold line
            _write_bullets(side[0], column.bullets, heading=column.heading)


def _frame(deck: _Builder, title: str, notes: str | None) -> tuple[Any, tuple[int, int, int, int]]:
    """A content slide whose content placeholder makes room for a table or chart: its box."""
    slide, placeholders = deck.add("content", title, notes)
    if placeholders:
        box = _largest(placeholders)
        frame = (box.left, box.top, box.width, box.height)
        _remove(*placeholders)
    else:  # no content placeholder: below the title, with the title's margins
        margin = Pt(36)
        frame = (margin, Pt(126), deck.width - 2 * margin, deck.height - Pt(126) - margin)
    return slide, frame


def _table_slides(deck: _Builder, title: str, notes: str | None, table: Table) -> None:
    parts = _chunks(table.rows, MAX_TABLE_ROWS)
    if len(parts) > 1:
        deck.warnings.append(
            f'"{title}": {len(table.rows)} rows, continued on {len(parts) - 1} more slide(s).'
        )
    # Each column as wide as its longest text needs, within bounds: a name column wider than a number's.
    weights = [
        min(40, max(6, len(heading), *(len(_cell(row[column])) for row in table.rows)))
        for column, heading in enumerate(table.columns)
    ]
    for index, (part_title, rows) in enumerate(zip(_titles(title, len(parts)), parts, strict=True)):
        pptx_slide, (left, top, width, height) = _frame(deck, part_title, notes if index == 0 else None)
        # Fewer rows, larger text: a short table does not sit small at the top of its slide.
        size = 18 if len(rows) <= 4 else 16 if len(rows) <= 8 else 14
        row_height = Pt(size * 2)
        shape = pptx_slide.shapes.add_table(
            len(rows) + 1, len(table.columns), left, top, width, min(height, row_height * (len(rows) + 1))
        )
        cells = shape.table
        for column, weight in zip(cells.columns, weights, strict=True):
            column.width = int(width * weight / sum(weights))
        for column, heading in enumerate(table.columns):
            cells.cell(0, column).text = _clean(heading)
        for row_number, row in enumerate(rows, start=1):
            for column, value in enumerate(row):
                cells.cell(row_number, column).text = _cell(value)
                if not isinstance(value, str):
                    cells.cell(row_number, column).text_frame.paragraphs[0].alignment = PP_ALIGN.RIGHT
        for row_cells in cells.rows:
            for cell in row_cells.cells:
                for paragraph in cell.text_frame.paragraphs:
                    for run in paragraph.runs:
                        run.font.size = Pt(size)


CHART_TYPES = {
    "bar": XL_CHART_TYPE.COLUMN_CLUSTERED,
    "line": XL_CHART_TYPE.LINE_MARKERS,
    "pie": XL_CHART_TYPE.PIE,
}


def _chart_slide(deck: _Builder, title: str, notes: str | None, chart_spec: Chart) -> None:
    series = chart_spec.series[:1] if chart_spec.kind == "pie" else chart_spec.series
    if len(series) < len(chart_spec.series):
        deck.warnings.append(f'"{title}": a pie shows one series; only "{series[0].name}" is drawn.')
    data = CategoryChartData()
    data.categories = [_clean(category) for category in chart_spec.categories]
    for one in series:
        data.add_series(_clean(one.name), one.values)
    pptx_slide, (left, top, width, height) = _frame(deck, title, notes)
    chart = pptx_slide.shapes.add_chart(CHART_TYPES[chart_spec.kind], left, top, width, height, data).chart
    chart.has_title = False  # the slide's title says what the chart shows
    chart.font.size = Pt(14)
    # The colours are the template's theme; the series' names in a legend when there are several.
    chart.has_legend = chart_spec.kind != "pie" and len(series) > 1
    if chart.has_legend:
        chart.legend.position = XL_LEGEND_POSITION.BOTTOM
        chart.legend.include_in_layout = False
    plot = chart.plots[0]
    if chart_spec.kind == "pie":
        # Each slice named, with its share, beside it.
        plot.has_data_labels = True
        labels = plot.data_labels
        labels.number_format, labels.number_format_is_linked = "0%", False
        labels.show_category_name, labels.show_percentage, labels.show_value = True, True, False
        labels.position = XL_LABEL_POSITION.OUTSIDE_END
        return

    plot.vary_by_categories = False  # one series, one colour
    if chart_spec.kind == "bar":
        plot.gap_width = 70
    else:
        for line in plot.series:
            line.smooth = False
            line.format.line.width = Pt(2.5)
    category_axis = chart.category_axis
    category_axis.major_tick_mark = XL_TICK_MARK.NONE
    category_axis.format.line.color.rgb = LIGHT_GREY
    values = [value for one in series for value in one.values]
    labelled = len(values) <= 24 if chart_spec.kind == "bar" else len(series) == 1 and len(values) <= 12
    if labelled:
        # Each value on its mark, so no value axis or grid lines are needed.
        plot.has_data_labels = True
        labels = plot.data_labels
        labels.number_format, labels.number_format_is_linked = _number_format(values), False
        labels.position = (
            XL_LABEL_POSITION.OUTSIDE_END if chart_spec.kind == "bar" else XL_LABEL_POSITION.ABOVE
        )
        chart.value_axis.visible = False
        chart.value_axis.has_major_gridlines = False
    else:
        chart.value_axis.major_tick_mark = XL_TICK_MARK.NONE
        chart.value_axis.format.line.fill.background()
        chart.value_axis.major_gridlines.format.line.color.rgb = LIGHT_GREY


LIGHT_GREY = RGBColor(0xD9, 0xDE, 0xE5)


def _number_format(values: list[float]) -> str:
    """Labels as precise as the data: 7,400 or 2.9 or 3.25."""
    decimals = max((len(f"{value:g}".partition(".")[2]) for value in values), default=0)
    return "#,##0" if decimals == 0 else "#,##0." + "0" * min(decimals, 3)


def build_presentation(spec: Deck, author: str = "", template: Path | None = TEMPLATE) -> Built:
    """The deck's bytes (.pptx): a title slide from the deck's title and subtitle, then its slides.
    `author` is who it is made for, shown in PowerPoint's File > Info."""
    deck = _Builder(template)
    # Otherwise the template's: python-pptx's own says "Steve Canny", 2013.
    properties, now = deck.prs.core_properties, datetime.now(UTC)
    properties.title, properties.author, properties.last_modified_by = _clean(spec.title), author, author
    properties.created, properties.modified, properties.revision = now, now, 1

    _, placeholders = deck.add("title", spec.title, None)
    if spec.subtitle and placeholders:
        types = [ph.placeholder_format.type for ph in placeholders]
        subtitle = (
            placeholders[types.index(PP_PLACEHOLDER.SUBTITLE)]
            if PP_PLACEHOLDER.SUBTITLE in types
            else placeholders[0]
        )
        subtitle.text_frame.text = _clean(spec.subtitle)
        placeholders.remove(subtitle)
    _remove(*placeholders)

    # Slide's validator made sure each slide has what its layout needs.
    for slide in spec.slides:
        title, notes = slide.title, slide.notes
        match slide:
            case Slide(layout="section"):
                _, placeholders = deck.add("section", title, notes)
                _remove(*placeholders)
            case Slide(layout="bullets" | "closing", bullets=list() as bullets):
                _bullets_slides(deck, title, notes, bullets)
            case Slide(layout="two_column", left=Column() as left, right=Column() as right):
                _two_column_slide(deck, title, notes, left, right)
            case Slide(layout="table", table=Table() as table):
                _table_slides(deck, title, notes, table)
            case Slide(layout="chart", chart=Chart() as chart):
                _chart_slide(deck, title, notes, chart)
    return Built(content=deck.save(), slides=len(deck.prs.slides), warnings=deck.warnings)
