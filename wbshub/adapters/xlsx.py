import posixpath
import re
import xml.etree.ElementTree as ET
from datetime import date, timedelta
import io
import re
import zipfile
from xml.sax.saxutils import escape


def _column(index: int) -> str:
    result = ""
    while index > 0:
        index, remainder = divmod(index - 1, 26)
        result = chr(65 + remainder) + result
    return result


def _cell(ref: str, value, style_id: int = 0) -> str:
    style = f' s="{style_id}"' if style_id else ""
    if value is None:
        return f'<c r="{ref}"{style}/>'
    if isinstance(value, bool):
        value = "はい" if value else "いいえ"
    if isinstance(value, (int, float)):
        return f'<c r="{ref}"{style}><v>{value}</v></c>'
    text = escape(str(value))
    preserve = ' xml:space="preserve"' if text != text.strip() or "\n" in text else ""
    return f'<c r="{ref}" t="inlineStr"{style}><is><t{preserve}>{text}</t></is></c>'


def _sheet_name(name: str) -> str:
    cleaned = re.sub(r"[\[\]:*?/\\]", "_", name or "Sheet1").strip() or "Sheet1"
    return cleaned[:31]




def _sheet_xml(sheet_data):
    headers = list(sheet_data["headers"])
    rows = [list(row) for row in sheet_data.get("rows", [])]
    all_rows = [headers] + rows
    cell_styles = sheet_data.get("cell_styles", [])
    header_styles = sheet_data.get("header_styles", [])
    row_xml = []
    for row_index, row in enumerate(all_rows, start=1):
        cells = []
        for col_index, value in enumerate(row, start=1):
            if row_index == 1:
                style_id = header_styles[col_index - 1] if col_index - 1 < len(header_styles) else 1
            else:
                style_row = cell_styles[row_index - 2] if row_index - 2 < len(cell_styles) else []
                style_id = style_row[col_index - 1] if col_index - 1 < len(style_row) else 0
            cells.append(_cell(f"{_column(col_index)}{row_index}", value, style_id))
        row_xml.append(f'<row r="{row_index}">{"".join(cells)}</row>')

    widths = sheet_data.get("widths")
    if not widths:
        widths = []
        for col_index in range(len(headers)):
            longest = len(str(headers[col_index]))
            for row in rows:
                if col_index < len(row) and row[col_index] is not None:
                    longest = max(longest, len(str(row[col_index])))
            widths.append(min(60, max(10, longest + 2)))
    cols_xml = "".join(
        f'<col min="{index}" max="{index}" width="{width}" customWidth="1"/>'
        for index, width in enumerate(widths, start=1)
    )
    last_ref = f"{_column(max(1, len(headers)))}{len(all_rows)}"
    freeze_rows = int(sheet_data.get("freeze_rows", 1))
    freeze_columns = int(sheet_data.get("freeze_columns", 0))
    if freeze_rows or freeze_columns:
        top_left = f"{_column(freeze_columns + 1)}{freeze_rows + 1}"
        active_pane = "bottomRight" if freeze_rows and freeze_columns else ("bottomLeft" if freeze_rows else "topRight")
        pane = f'<pane xSplit="{freeze_columns}" ySplit="{freeze_rows}" topLeftCell="{top_left}" activePane="{active_pane}" state="frozen"/>'
    else:
        pane = ""
    auto_filter = f'<autoFilter ref="A1:{last_ref}"/>' if sheet_data.get("auto_filter", True) else ""
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f'<dimension ref="A1:{last_ref}"/>'
        f'<sheetViews><sheetView workbookViewId="0">{pane}</sheetView></sheetViews>'
        '<sheetFormatPr defaultRowHeight="18"/>'
        f"<cols>{cols_xml}</cols>"
        f"<sheetData>{''.join(row_xml)}</sheetData>"
        f"{auto_filter}</worksheet>"
    )


def _styles_xml():
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<fonts count="2">'
        '<font><sz val="10"/><name val="Yu Gothic UI"/></font>'
        '<font><b/><sz val="10"/><name val="Yu Gothic UI"/><color rgb="FFFFFFFF"/></font>'
        "</fonts>"
        '<fills count="9">'
        '<fill><patternFill patternType="none"/></fill>'
        '<fill><patternFill patternType="gray125"/></fill>'
        '<fill><patternFill patternType="solid"><fgColor rgb="FF1F4E79"/><bgColor indexed="64"/></patternFill></fill>'
        '<fill><patternFill patternType="solid"><fgColor rgb="FFDCEBFA"/><bgColor indexed="64"/></patternFill></fill>'
        '<fill><patternFill patternType="solid"><fgColor rgb="FFDDF2E1"/><bgColor indexed="64"/></patternFill></fill>'
        '<fill><patternFill patternType="solid"><fgColor rgb="FFEDE5FA"/><bgColor indexed="64"/></patternFill></fill>'
        '<fill><patternFill patternType="solid"><fgColor rgb="FFF0F2F5"/><bgColor indexed="64"/></patternFill></fill>'
        '<fill><patternFill patternType="solid"><fgColor rgb="FFFFE8E8"/><bgColor indexed="64"/></patternFill></fill>'
        '<fill><patternFill patternType="solid"><fgColor rgb="FFDDEBF7"/><bgColor indexed="64"/></patternFill></fill>'
        "</fills>"
        '<borders count="2">'
        "<border><left/><right/><top/><bottom/><diagonal/></border>"
        '<border><left style="thin"><color rgb="FFD9D9D9"/></left>'
        '<right style="thin"><color rgb="FFD9D9D9"/></right>'
        '<top style="thin"><color rgb="FFD9D9D9"/></top>'
        '<bottom style="thin"><color rgb="FFD9D9D9"/></bottom><diagonal/></border>'
        "</borders>"
        '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
        '<cellXfs count="8">'
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="1" xfId="0" applyBorder="1" applyAlignment="1"><alignment vertical="center" wrapText="1"/></xf>'
        '<xf numFmtId="0" fontId="1" fillId="2" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment vertical="center" horizontal="center" wrapText="1"/></xf>'
        '<xf numFmtId="0" fontId="0" fillId="3" borderId="1" xfId="0" applyFill="1" applyBorder="1" applyAlignment="1"><alignment vertical="center" horizontal="center"/></xf>'
        '<xf numFmtId="0" fontId="0" fillId="4" borderId="1" xfId="0" applyFill="1" applyBorder="1" applyAlignment="1"><alignment vertical="center" horizontal="center"/></xf>'
        '<xf numFmtId="0" fontId="0" fillId="5" borderId="1" xfId="0" applyFill="1" applyBorder="1" applyAlignment="1"><alignment vertical="center" horizontal="center"/></xf>'
        '<xf numFmtId="0" fontId="0" fillId="6" borderId="1" xfId="0" applyFill="1" applyBorder="1" applyAlignment="1"><alignment vertical="center" horizontal="center"/></xf>'
        '<xf numFmtId="0" fontId="0" fillId="7" borderId="1" xfId="0" applyFill="1" applyBorder="1" applyAlignment="1"><alignment vertical="center" horizontal="center"/></xf>'
        '<xf numFmtId="0" fontId="0" fillId="8" borderId="1" xfId="0" applyFill="1" applyBorder="1" applyAlignment="1"><alignment vertical="center" horizontal="center"/></xf>'
        '</cellXfs><cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>'
        '<dxfs count="0"/><tableStyles count="0" defaultTableStyle="TableStyleMedium2" defaultPivotStyle="PivotStyleLight16"/>'
        "</styleSheet>"
    )


def build_xlsx_sheets(sheets: list[dict]) -> bytes:
    if not sheets:
        raise ValueError("少なくとも1シート必要です")
    names = []
    for index, sheet_data in enumerate(sheets, start=1):
        name = _sheet_name(sheet_data.get("name") or f"Sheet{index}")
        if name.casefold() in {item.casefold() for item in names}:
            name = _sheet_name(f"{name}_{index}")
        names.append(name)
    overrides = "".join(
        f'<Override PartName="/xl/worksheets/sheet{index}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        for index in range(1, len(sheets) + 1)
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
        f"{overrides}</Types>"
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        "</Relationships>"
    )
    sheet_entries = "".join(
        f'<sheet name="{escape(name)}" sheetId="{index}" r:id="rId{index}"/>'
        for index, name in enumerate(names, start=1)
    )
    workbook = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f"<sheets>{sheet_entries}</sheets></workbook>"
    )
    sheet_rels = "".join(
        f'<Relationship Id="rId{index}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{index}.xml"/>'
        for index in range(1, len(sheets) + 1)
    )
    styles_id = len(sheets) + 1
    workbook_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        f"{sheet_rels}"
        f'<Relationship Id="rId{styles_id}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
        "</Relationships>"
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", content_types)
        archive.writestr("_rels/.rels", root_rels)
        archive.writestr("xl/workbook.xml", workbook)
        archive.writestr("xl/_rels/workbook.xml.rels", workbook_rels)
        archive.writestr("xl/styles.xml", _styles_xml())
        for index, sheet_data in enumerate(sheets, start=1):
            archive.writestr(f"xl/worksheets/sheet{index}.xml", _sheet_xml(sheet_data))
    return buffer.getvalue()


def _relationship_path(part_name, relationship):
    target = relationship.attrib["Target"]
    if relationship.get("TargetMode") == "External":
        raise ValueError("外部のシートは読み込めません。")
    if target.startswith("/"):
        return target.lstrip("/")
    return posixpath.normpath(posixpath.join(posixpath.dirname(part_name), target))


def _cell_value(cell, shared):
    kind = cell.get("t", "n")
    if kind == "inlineStr":
        return _spreadsheet_text(cell.find("{*}is"))
    value = cell.findtext("{*}v")
    if value is None:
        return None
    if kind == "s":
        return shared[int(value)]
    if kind != "n":
        return value
    number = float(value)
    return int(number) if number.is_integer() else number


def _spreadsheet_text(element):
    if element is None:
        return ""
    elements = element.findall("{*}t") + element.findall("{*}r/{*}t")
    return "".join(text.text or "" for text in elements)


def read_first_sheet(source):
    """Return (row number, cells) pairs and the workbook's date system."""
    try:
        with zipfile.ZipFile(source) as archive:
            def xml(name):
                return ET.fromstring(archive.read(name))

            root = xml("_rels/.rels")
            link = next(rel for rel in root if rel.get("Type", "").endswith("/officeDocument"))
            workbook_path = _relationship_path("", link)
            workbook = xml(workbook_path)
            folder, filename = posixpath.split(workbook_path)
            rels = xml(posixpath.join(folder, "_rels", filename + ".rels"))
            sheet = workbook.find("{*}sheets/{*}sheet")
            if sheet is None:
                raise ValueError("Excelにシートがありません。")
            sheet_ref = next(value for key, value in sheet.attrib.items() if key.endswith("}id"))
            sheet_link = next(rel for rel in rels if rel.get("Id") == sheet_ref)
            if not sheet_link.get("Type", "").endswith("/worksheet"):
                raise ValueError("最初のシートに作業表がありません。")
            shared_link = next((rel for rel in rels if rel.get("Type", "").endswith("/sharedStrings")), None)
            shared = [] if shared_link is None else [
                _spreadsheet_text(element) for element in xml(_relationship_path(workbook_path, shared_link))
            ]
            props = workbook.find("{*}workbookPr")
            date_1904 = props is not None and props.get("date1904") in ("1", "true")
            rows = []
            for number, row in enumerate(xml(_relationship_path(workbook_path, sheet_link)).findall("{*}sheetData/{*}row"), 1):
                cells = {}
                for cell in row.findall("{*}c"):
                    column = re.match(r"[A-Z]+", cell.attrib["r"])
                    if column is None:
                        raise ValueError("セルの列番号が正しくありません。")
                    cells[column[0]] = _cell_value(cell, shared)
                rows.append((int(row.get("r", number)), cells))
            return rows, date_1904
    except (zipfile.BadZipFile, ET.ParseError, KeyError, IndexError, StopIteration, OverflowError) as exc:
        raise ValueError("Excelファイルを読み取れません。") from exc


def excel_date(value, date_1904):
    day = int(value)
    if date_1904:
        return date(1904, 1, 1) + timedelta(days=day)
    # Excel's 1900 calendar reserves serial 60 for a date that did not exist.
    if day == 60:
        raise ValueError("1900/02/29 は実在しない日付です。")
    return date(1899, 12, 31) + timedelta(days=day - int(day > 60))
