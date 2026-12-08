# -*- coding: utf-8 -*-
"""
A spreadsheet file (.xlsx, Office Open XML) written as it is made, for export.csv.py: one sheet, a header row of
texts, then rows of a local day or time (a number of days, shown as a date) and numbers. Excel, LibreOffice, Numbers
and Google Sheets read it whatever the computer's regional settings, unlike a CSV file, whose separators and decimal
mark must be the computer's (Excel on a Mac set to English (Switzerland) splits a French CSV at its decimal commas).

The file is a zip of XML parts, which Python's zipfile writes to a stream that cannot seek (the visitor's
connection): the sizes of a part after it. Only what spreadsheets need: no shared strings (the header's texts are in
their cells), no cell references (the cells of a row follow each other, an empty one is "<c/>").

Kept compatible with Python 3.7 (system python3 of the Raspberry Pis) and free of third-party modules.
"""

import datetime
import re
import zipfile
from xml.sax.saxutils import escape

CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
# Day 0 of Excel's dates: 30 December 1899 (its days count from 1 January 1900 as 1, with a 29 February 1900 that
# never was; the same numbers from 1 March 1900)
EPOCH = datetime.date(1899, 12, 30).toordinal()
# Styles of the cells (cellXfs of STYLES): a local time, a local day, a text of the header
TIME_STYLE, DAY_STYLE, HEADER_STYLE = 1, 2, 3
# Characters that XML 1.0 refuses (a label from the database, possibly from a remote station)
NOT_XML = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f￾￿]")
HEADER = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
RELATIONS = "http://schemas.openxmlformats.org/package/2006/relationships"
DOCUMENT = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
OFFICE = "application/vnd.openxmlformats-officedocument.spreadsheetml."

CONTENT_TYPES = (HEADER + '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                 '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                 '<Default Extension="xml" ContentType="application/xml"/>'
                 '<Override PartName="/xl/workbook.xml" ContentType="' + OFFICE + 'sheet.main+xml"/>'
                 '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="' + OFFICE + 'worksheet+xml"/>'
                 '<Override PartName="/xl/styles.xml" ContentType="' + OFFICE + 'styles+xml"/></Types>')
PACKAGE_RELATIONS = (HEADER + '<Relationships xmlns="' + RELATIONS + '">'
                     '<Relationship Id="rId1" Type="' + DOCUMENT + '/officeDocument" Target="xl/workbook.xml"/>'
                     '</Relationships>')
WORKBOOK_RELATIONS = (HEADER + '<Relationships xmlns="' + RELATIONS + '">'
                      '<Relationship Id="rId1" Type="' + DOCUMENT + '/worksheet" Target="worksheets/sheet1.xml"/>'
                      '<Relationship Id="rId2" Type="' + DOCUMENT + '/styles" Target="styles.xml"/>'
                      '</Relationships>')
# The default style, a local time, a local day (as Excel writes ISO dates), the header's texts in bold
STYLES = (HEADER + '<styleSheet xmlns="' + MAIN + '">'
          '<numFmts count="2"><numFmt numFmtId="164" formatCode="yyyy-mm-dd hh:mm"/>'
          '<numFmt numFmtId="165" formatCode="yyyy-mm-dd"/></numFmts>'
          '<fonts count="2"><font><sz val="11"/><name val="Calibri"/></font>'
          '<font><b/><sz val="11"/><name val="Calibri"/></font></fonts>'
          '<fills count="2"><fill><patternFill patternType="none"/></fill>'
          '<fill><patternFill patternType="gray125"/></fill></fills>'
          '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
          '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
          '<cellXfs count="4"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
          '<xf numFmtId="164" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>'
          '<xf numFmtId="165" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>'
          '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/></cellXfs>'
          '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>')

days = {}  # "YYYY-MM-DD": Excel's number of the day, of the days already converted


def text(value):
    """`value` as the text of an XML element."""
    return escape(NOT_XML.sub("", str(value)))


def serial(label):
    """Excel's number of a local day "YYYY-MM-DD" or time "YYYY-MM-DD HH:MM": its days since 30 December 1899, the
    time of day as their fraction (a spreadsheet then shows it as a date)."""
    day = days.get(label[:10])
    if day is None:
        day = days[label[:10]] = datetime.date(int(label[:4]), int(label[5:7]), int(label[8:10])).toordinal() - EPOCH
    if len(label) <= 10:
        return str(day)
    return repr(day + (int(label[11:13]) * 60 + int(label[14:16])) / 1440.0)


def text_cell(value, style=None):
    return ('<c t="inlineStr"' + ('' if style is None else ' s="%d"' % style) + '><is><t>' + text(value) +
            '</t></is></c>')


class Book:
    """The file, written to the binary stream `out` (which needs only write() and flush()): its header row of
    `columns`, then rows(), then close(). `daily`: its first column holds local days, else local times."""

    def __init__(self, out, sheet, columns, daily):
        self.closed = False
        self.zip = zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED)
        self.zip.writestr("[Content_Types].xml", CONTENT_TYPES)
        self.zip.writestr("_rels/.rels", PACKAGE_RELATIONS)
        self.zip.writestr("xl/workbook.xml", HEADER + '<workbook xmlns="' + MAIN + '" xmlns:r="' + DOCUMENT + '">'
                          '<sheets><sheet name="' + text(sheet[:31]) + '" sheetId="1" r:id="rId1"/></sheets>'
                          '</workbook>')
        self.zip.writestr("xl/_rels/workbook.xml.rels", WORKBOOK_RELATIONS)
        self.zip.writestr("xl/styles.xml", STYLES)
        self.date_style = DAY_STYLE if daily else TIME_STYLE
        # Widths: a date or a time and a header's text seen whole (Excel shows "####" for a date that does not fit)
        widths = [11 if daily else 17] + [max(10, min(len(name) + 2, 40)) for name in columns[1:]]
        self.sheet = self.zip.open("xl/worksheets/sheet1.xml", "w")
        self.sheet.write((HEADER + '<worksheet xmlns="' + MAIN + '"><sheetViews><sheetView workbookViewId="0">'
                          # The header row stays in view
                          '<pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/>'
                          '</sheetView></sheetViews><cols>' +
                          "".join('<col min="%d" max="%d" width="%d" customWidth="1"/>' % (index, index, width)
                                  for index, width in enumerate(widths, 1)) +
                          '</cols><sheetData><row>' + "".join(text_cell(name, HEADER_STYLE) for name in columns) +
                          '</row>').encode("utf-8"))

    def rows(self, lines):
        """Writes the lines of csv_export.chunk_lines(): "label;value;value...", the values with decimal points
        (as the numbers of the file), an empty value for a sensor without measure."""
        rows = []
        for line in lines:
            label, _, values = line.partition(";")
            rows.append('<row><c s="%d"><v>%s</v></c>' % (self.date_style, serial(label)) +
                        ('<c><v>' + values.replace(";", "</v></c><c><v>") + "</v></c></row>")
                        .replace("<c><v></v></c>", "<c/>"))
        self.sheet.write("".join(rows).encode("utf-8"))

    def note(self, message):
        """A last row with `message` in its first cell: why the file stops there."""
        self.sheet.write(("<row>" + text_cell(message) + "</row>").encode("utf-8"))

    def close(self):
        """Ends the file, once (also when its visitor left: for nobody)."""
        if self.closed:
            return
        self.closed = True
        self.sheet.write(b"</sheetData></worksheet>")
        self.sheet.close()
        self.zip.close()
