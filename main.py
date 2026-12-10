#!/usr/bin/env python3

import argparse
from dataclasses import dataclass, field
import math
from pathlib import Path
import re
import sys
import time
import xml.etree.ElementTree as ET


NO_CHARACTER_STYLE = "CharacterStyle/$ID/[No character style]"
NO_CHARACTER_STYLE_NAME = "$ID/[No character style]"
BASIC_PARAGRAPH_STYLE = "ParagraphStyle/$ID/NormalParagraphStyle"
BASIC_PARAGRAPH_STYLE_NAME = "$ID/NormalParagraphStyle"
DEFAULT_PARAGRAPH_STYLE_NAME = "$ID/NormalParagraphStyle"
GOTHIC_STYLE = "CharacterStyle/ゴシック"
EM_DASH_STYLE = "CharacterStyle/エムダッシュ"
HEADING_STYLE = "ParagraphStyle/章見出し"

DEFAULT_FONT_SIZE_Q = 12.0
DEFAULT_LINE_SPACING_H = 9
MM_PER_QH = 0.25

THREE_MM_IN_POINTS = 3 / 25.4 * 72
WATCH_INTERVAL_SECONDS = 1.0


@dataclass(slots=True)
class Run:
    """同じ文字属性を持つ一続きのテキスト、または改ページ。"""

    text: str | None = None
    character_style: str = NO_CHARACTER_STYLE
    attributes: dict[str, str] = field(default_factory=dict)
    page_break: bool = False


@dataclass(slots=True)
class Paragraph:
    """ICMLの一つのParagraphStyleRangeに対応する段落。"""

    text: str
    paragraph_style: str = BASIC_PARAGRAPH_STYLE


INLINE_PATTERN = re.compile(
    r"(?P<page_break><pgbr\s*/>)"
    r"|(?P<ruby>\|(?P<ruby_base>[^|<>\r\n]+)<(?P<ruby_text>[^<>\r\n]+)>)"
    r"|(?P<bold>\*\*(?P<bold_text>[^*]+)\*\*)"
    r"|(?P<emphasis>\*(?P<emphasis_text>[^*]+)\*)"
    r"|(?P<punctuation>！？)"
    r"|(?P<number>(?<![\d.])(?:\d+\.\d+|\d{2,3})(?![\d.]))"
    r"|(?P<em_dash>——)"
)


def _append_run(runs: list[Run], run: Run) -> None:
    """同じ書式の隣接テキストをまとめ、冗長なXMLを避ける。"""

    if run.text == "":
        return
    if (
        runs
        and not run.page_break
        and not runs[-1].page_break
        and runs[-1].character_style == run.character_style
        and runs[-1].attributes == run.attributes
    ):
        runs[-1].text = (runs[-1].text or "") + (run.text or "")
    else:
        runs.append(run)


def _parse_inline(
    text: str,
    character_style: str = NO_CHARACTER_STYLE,
    attributes: dict[str, str] | None = None,
) -> list[Run]:
    """インラインMarkdownを書式情報を持つRun列へ変換する。"""

    inherited_attributes = dict(attributes or {})
    runs: list[Run] = []
    position = 0

    for match in INLINE_PATTERN.finditer(text):
        if match.start() > position:
            _append_run(
                runs,
                Run(
                    text=text[position : match.start()],
                    character_style=character_style,
                    attributes=dict(inherited_attributes),
                ),
            )

        kind = match.lastgroup
        if kind == "page_break":
            runs.append(Run(page_break=True))
        elif kind == "ruby":
            ruby_attributes = dict(inherited_attributes)
            ruby_attributes.update(
                {
                    "RubyFlag": "1",
                    "RubyString": match.group("ruby_text"),
                    "RubyType": "GroupRuby",
                }
            )
            _append_run(
                runs,
                Run(
                    text=match.group("ruby_base"),
                    character_style=character_style,
                    attributes=ruby_attributes,
                ),
            )
        elif kind == "bold":
            for nested in _parse_inline(
                match.group("bold_text"), GOTHIC_STYLE, inherited_attributes
            ):
                _append_run(runs, nested)
        elif kind == "emphasis":
            kenten_attributes = dict(inherited_attributes)
            kenten_attributes["KentenKind"] = "KentenSmallBlackCircle"
            for nested in _parse_inline(
                match.group("emphasis_text"), character_style, kenten_attributes
            ):
                _append_run(runs, nested)
        elif kind == "punctuation":
            tcy_attributes = dict(inherited_attributes)
            tcy_attributes["Tatechuyoko"] = "true"
            _append_run(
                runs,
                Run(
                    text="!?",
                    character_style=character_style,
                    attributes=tcy_attributes,
                ),
            )
        elif kind == "number":
            tcy_attributes = dict(inherited_attributes)
            tcy_attributes["Tatechuyoko"] = "true"
            _append_run(
                runs,
                Run(
                    text=match.group(),
                    character_style=character_style,
                    attributes=tcy_attributes,
                ),
            )
        elif kind == "em_dash":
            _append_run(
                runs,
                Run(
                    text="——",
                    character_style=EM_DASH_STYLE,
                    attributes=dict(inherited_attributes),
                ),
            )

        position = match.end()

    if position < len(text):
        _append_run(
            runs,
            Run(
                text=text[position:],
                character_style=character_style,
                attributes=dict(inherited_attributes),
            ),
        )

    return runs


def _parse_paragraphs(markdown: str) -> list[Paragraph]:
    """改行と`***`を段落境界へ変換し、見出しを判定する。"""

    normalized = markdown.replace("\r\n", "\n").replace("\r", "\n")
    parts = re.split(r"(?:\n+)|(\*{3})", normalized)
    paragraphs: list[Paragraph] = []

    for part in parts:
        if part is None or part == "":
            continue
        if part == "***":
            paragraphs.append(Paragraph("\r　＊＊＊\r"))
            continue

        heading = re.fullmatch(r"## (.+)", part)
        if heading:
            paragraphs.append(Paragraph(heading.group(1), HEADING_STYLE))
        else:
            paragraphs.append(Paragraph(part))

    return paragraphs or [Paragraph("")]


def _add_based_on(style: ET.Element, parent_style: str) -> ET.Element:
    """Pandoc形式のBasedOnプロパティをスタイルへ追加する。"""

    properties = ET.SubElement(style, "Properties")
    based_on = ET.SubElement(properties, "BasedOn", type="object")
    based_on.text = parent_style
    return properties


def _add_style_definitions(
    document: ET.Element, font_size_q: float, line_spacing_h: float
) -> None:
    """Pandoc互換のルートスタイル群と参照スタイルを宣言する。"""

    character_group = ET.SubElement(
        document, "RootCharacterStyleGroup", Self="ricedoc_character_styles"
    )
    ET.SubElement(
        character_group,
        "CharacterStyle",
        Self=NO_CHARACTER_STYLE,
        Name=NO_CHARACTER_STYLE_NAME,
    )
    gothic_style = ET.SubElement(
        character_group,
        "CharacterStyle",
        Self=GOTHIC_STYLE,
        Name="ゴシック",
    )
    _add_based_on(gothic_style, NO_CHARACTER_STYLE)
    em_dash_style = ET.SubElement(
        character_group,
        "CharacterStyle",
        Self=EM_DASH_STYLE,
        Name="エムダッシュ",
    )
    _add_based_on(em_dash_style, NO_CHARACTER_STYLE)

    paragraph_group = ET.SubElement(
        document, "RootParagraphStyleGroup", Self="ricedoc_paragraph_styles"
    )
    normal_style = ET.SubElement(
        paragraph_group,
        "ParagraphStyle",
        Self=BASIC_PARAGRAPH_STYLE_NAME,
        Name=BASIC_PARAGRAPH_STYLE_NAME,
        PointSize=f"{_qh_to_points(font_size_q):.12g}",
        Imported="false",
        NextStyle=BASIC_PARAGRAPH_STYLE,
        SplitDocument="false",
        EmitCss="true",
        IncludeClass="true",
        ExtendedKeyboardShortcut="0 0 0",
        EmptyNestedStyles="true",
        EmptyLineStyles="true",
        EmptyGrepStyles="true",
        KeyboardShortcut="0 0",
    )
    normal_properties = ET.SubElement(normal_style, "Properties")
    normal_based_on = ET.SubElement(normal_properties, "BasedOn", type="string")
    normal_based_on.text = DEFAULT_PARAGRAPH_STYLE_NAME
    normal_leading = ET.SubElement(normal_properties, "Leading", type="unit")
    normal_leading.text = f"{_qh_to_points(line_spacing_h):.12g}"
    normal_preview_color = ET.SubElement(
        normal_properties, "PreviewColor", type="enumeration"
    )
    normal_preview_color.text = "Nothing"

    heading_style = ET.SubElement(
        paragraph_group,
        "ParagraphStyle",
        Self=HEADING_STYLE,
        Name="章見出し",
        LeftIndent=f"{THREE_MM_IN_POINTS:.12g}",
    )
    _add_based_on(heading_style, BASIC_PARAGRAPH_STYLE)

    table_group = ET.SubElement(
        document, "RootTableStyleGroup", Self="ricedoc_table_styles"
    )
    ET.SubElement(table_group, "TableStyle", Self="TableStyle/Table", Name="Table")
    cell_group = ET.SubElement(
        document, "RootCellStyleGroup", Self="ricedoc_cell_styles"
    )
    ET.SubElement(
        cell_group,
        "CellStyle",
        Self="CellStyle/Cell",
        AppliedParagraphStyle="ParagraphStyle/$ID/[No paragraph style]",
        Name="Cell",
    )


def _qh_to_points(value: float) -> float:
    """Q/H単位をPostScriptポイントへ換算する。"""

    return value * MM_PER_QH / 25.4 * 72


def _validate_measurement(value: float, name: str) -> float:
    """APIへ渡された組版寸法が正の有限値であることを確認する。"""

    try:
        number = float(value)
    except (TypeError, ValueError) as error:
        raise ValueError(f"{name}は数値で指定してください。") from error
    if not math.isfinite(number) or number <= 0:
        raise ValueError(f"{name}は0より大きい有限の数値で指定してください。")
    return number


def _build_document(
    paragraphs: list[Paragraph], font_size_q: float, line_spacing_h: float
) -> ET.Element:
    document = ET.Element("Document", DOMVersion="8.0", Self="ricedoc_doc")
    _add_style_definitions(document, font_size_q, line_spacing_h)

    story = ET.SubElement(
        document,
        "Story",
        Self="ricedoc_story",
        TrackChanges="false",
        StoryTitle="ricedoc",
        AppliedTOCStyle="n",
        AppliedNamedGrid="n",
    )
    ET.SubElement(
        story,
        "StoryPreference",
        OpticalMarginAlignment="true",
        OpticalMarginSize="12",
    )
    for paragraph_index, paragraph in enumerate(paragraphs):
        paragraph_range = ET.SubElement(
            story,
            "ParagraphStyleRange",
            AppliedParagraphStyle=paragraph.paragraph_style,
        )
        runs = _parse_inline(paragraph.text)
        if not runs:
            runs = [Run(text="")]

        for run in runs:
            if run.page_break:
                style_range = ET.SubElement(
                    paragraph_range,
                    "CharacterStyleRange",
                    AppliedCharacterStyle=NO_CHARACTER_STYLE,
                    ParagraphBreakType="NextPage",
                )
                ET.SubElement(style_range, "Br")
                continue

            range_attributes = {
                "AppliedCharacterStyle": run.character_style,
                **run.attributes,
            }
            style_range = ET.SubElement(
                paragraph_range, "CharacterStyleRange", range_attributes
            )
            content = ET.SubElement(style_range, "Content")
            content.text = run.text

        if paragraph_index < len(paragraphs) - 1 and not runs[-1].page_break:
            ET.SubElement(paragraph_range, "Br")

    return document


def markdown_to_icml(
    markdown: str,
    font_size_q: float = DEFAULT_FONT_SIZE_Q,
    line_spacing_h: float = DEFAULT_LINE_SPACING_H,
) -> str:
    """MarkdownをICMLへ変換する。文字サイズはQ、行間はHで指定する。"""

    font_size_q = _validate_measurement(font_size_q, "文字サイズ")
    line_spacing_h = _validate_measurement(line_spacing_h, "行間")
    document = _build_document(
        _parse_paragraphs(markdown), font_size_q, line_spacing_h
    )
    ET.indent(document, space="  ")
    body = ET.tostring(document, encoding="unicode", short_empty_elements=True)
    header = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<?aid style="50" type="snippet" readerVersion="6.0" '
        'featureSet="513" product="8.0(370)" ?>\n'
        '<?aid SnippetType="InCopyInterchange"?>\n'
    )
    return header + body + "\n"


def convert_file(
    source: Path,
    destination: Path,
    font_size_q: float = DEFAULT_FONT_SIZE_Q,
    line_spacing_h: float = DEFAULT_LINE_SPACING_H,
) -> None:
    """UTF-8のMarkdownファイルを読み、ICMLファイルへ変換する。"""

    markdown = source.read_text(encoding="utf-8-sig")
    destination.write_text(
        markdown_to_icml(markdown, font_size_q, line_spacing_h),
        encoding="utf-8",
        newline="\n",
    )


def _file_signature(source: Path) -> tuple[int, int]:
    """監視対象の更新を判定するためのファイル情報を返す。"""

    stat = source.stat()
    return stat.st_mtime_ns, stat.st_size


def _watch_file(
    source: Path,
    destination: Path,
    font_size_q: float,
    line_spacing_h: float,
    interval: float = WATCH_INTERVAL_SECONDS,
) -> None:
    """入力ファイルを監視し、更新されたらICMLを書き出す。"""

    last_signature = _file_signature(source)
    convert_file(source, destination, font_size_q, line_spacing_h)
    print(
        f"{source} を監視中です。終了するには Ctrl+C を押してください。",
        file=sys.stderr,
    )

    while True:
        time.sleep(interval)
        try:
            signature = _file_signature(source)
        except OSError as error:
            print(
                f"入力ファイルを確認できません。再試行します: {error}",
                file=sys.stderr,
            )
            continue

        if signature == last_signature:
            continue

        try:
            convert_file(source, destination, font_size_q, line_spacing_h)
        except OSError as error:
            print(
                f"更新後の書き出しに失敗しました。再試行します: {error}",
                file=sys.stderr,
            )
            continue

        last_signature = signature
        print(f"更新を検知して {destination} へ書き出しました。", file=sys.stderr)


def _cli_measurement(value: str, unit: str) -> float:
    """CLIの寸法値を解析する。単位記号は省略可能。"""

    normalized = value.strip().lower()
    suffixes = ("ha", "h") if unit == "H" else ("q",)
    for suffix in suffixes:
        if normalized.endswith(suffix):
            normalized = normalized[: -len(suffix)].strip()
            break
    try:
        return _validate_measurement(float(normalized), unit)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from error


def _font_size_argument(value: str) -> float:
    return _cli_measurement(value, "Q")


def _line_spacing_argument(value: str) -> float:
    return _cli_measurement(value, "H")


def _argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="MarkdownをICMLへ変換します（変換規則はREADME.mdを参照）。"
    )
    parser.add_argument("input", help="入力Markdownファイル。標準入力は '-'。")
    parser.add_argument(
        "output",
        nargs="?",
        help="出力ICMLファイル。省略時は入力と同名の.icmlファイル。",
    )
    parser.add_argument("-o", "--output-file", dest="output_file", help="出力ファイル")
    parser.add_argument(
        "--stdout", action="store_true", help="ファイルではなく標準出力へ書き出す"
    )
    parser.add_argument(
        "--watch",
        action="store_true",
        help="入力Markdownの更新を監視し、変更時にICMLを書き出す",
    )
    parser.add_argument(
        "--font-size",
        "--font-size-q",
        type=_font_size_argument,
        default=DEFAULT_FONT_SIZE_Q,
        metavar="Q",
        help=f"文字サイズ（Q、既定値: {DEFAULT_FONT_SIZE_Q:g}Q）",
    )
    parser.add_argument(
        "--line-spacing",
        "--leading-h",
        type=_line_spacing_argument,
        default=DEFAULT_LINE_SPACING_H,
        metavar="H",
        help=f"行間（H、既定値: {DEFAULT_LINE_SPACING_H:g}H）",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _argument_parser()
    args = parser.parse_args(argv)

    if args.output and args.output_file:
        parser.error("出力先は位置引数または -o のどちらか一方で指定してください。")
    if args.stdout and (args.output or args.output_file):
        parser.error("--stdout と出力ファイルは同時に指定できません。")
    if args.watch and args.input == "-":
        parser.error("--watch では入力ファイルを指定してください。")
    if args.watch and args.stdout:
        parser.error("--watch と --stdout は同時に指定できません。")

    if args.watch:
        source = Path(args.input)
        output_name = args.output or args.output_file
        destination = Path(output_name) if output_name else source.with_suffix(".icml")
        try:
            _watch_file(source, destination, args.font_size, args.line_spacing)
        except KeyboardInterrupt:
            print("ファイル監視を終了しました。", file=sys.stderr)
            return 0
        except OSError as error:
            parser.error(f"ファイルを変換できません: {error}")
        return 0

    if args.input == "-":
        markdown = sys.stdin.read()
        icml = markdown_to_icml(markdown, args.font_size, args.line_spacing)
        if not (args.output or args.output_file):
            sys.stdout.write(icml)
            return 0
    else:
        source = Path(args.input)
        try:
            markdown = source.read_text(encoding="utf-8-sig")
        except OSError as error:
            parser.error(f"入力ファイルを読み込めません: {error}")
        icml = markdown_to_icml(markdown, args.font_size, args.line_spacing)

    if args.stdout:
        sys.stdout.write(icml)
        return 0

    output_name = args.output or args.output_file
    if output_name:
        destination = Path(output_name)
    elif args.input != "-":
        destination = Path(args.input).with_suffix(".icml")
    else:
        sys.stdout.write(icml)
        return 0

    try:
        destination.write_text(icml, encoding="utf-8", newline="\n")
    except OSError as error:
        parser.error(f"出力ファイルへ書き込めません: {error}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
