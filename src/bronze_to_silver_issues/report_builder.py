from __future__ import annotations

import io
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from .issue_investigator import ISSUE_REPORT_COLUMNS, ISSUE_REPORT_HEADERS
from .log_parser import SurveyLogResult

logger = logging.getLogger(__name__)


# Two-tier header definition for Sheet 1 (Survey Logs Check)
HEADER_GROUPS = [
    ("run_summary", 1, 15),
    ("Parquet status", 16, 17),
    ("dq_report", 18, 23),
]

HEADER_COLUMNS = [
    # run_summary (1..15)
    "started",
    "finished",
    "seconds",
    "zone",
    "phase",
    "cycle",
    "upc",
    "status",
    "tables",
    "rows",
    "dq_pass",
    "dq_warn",
    "dq_fail",
    "dq_skip",
    "error",
    # Parquet status (16..17)
    "18 parquets",
    "Missing parquets",
    # dq_report (18..23)
    "status",
    "fail_count",
    "section",
    "check",
    "scope",
    "detail",
]


class ReportBuilder:
    """Builds a single two-sheet Excel workbook (.xlsx) for monitoring and issue diagnosis."""

    def __init__(
        self,
        results: List[SurveyLogResult],
        issue_rows: Optional[List[Dict[str, Any]]] = None,
    ):
        self.results = results
        self.issue_rows = issue_rows or []

    def build_excel_workbook(self) -> openpyxl.Workbook:
        """Create openpyxl Workbook with Sheet 1 ('Survey Logs Check') and Sheet 2 ('Bronze_Silver_Issues')."""
        wb = openpyxl.Workbook()

        # ------------------------------------------------------------------
        # Sheet 1: Survey Logs Check (Primary Monitoring Report)
        # ------------------------------------------------------------------
        ws1 = wb.active
        ws1.title = "Survey Logs Check"

        font_tier1 = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
        fill_tier1_run = PatternFill(start_color="1F4E78", end_color="1F4E78", fill_type="solid")
        fill_tier1_parquet = PatternFill(start_color="2F5597", end_color="2F5597", fill_type="solid")
        fill_tier1_dq = PatternFill(start_color="203764", end_color="203764", fill_type="solid")

        font_tier2 = Font(name="Calibri", size=10, bold=True, color="000000")
        fill_tier2 = PatternFill(start_color="D9E1F2", end_color="D9E1F2", fill_type="solid")

        thin_side = Side(border_style="thin", color="BFBFBF")
        thin_border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)

        align_center = Alignment(horizontal="center", vertical="center", wrap_text=True)
        align_left = Alignment(horizontal="left", vertical="center", wrap_text=True)

        red_fill = PatternFill(start_color="FFC7CE", end_color="FFC7CE", fill_type="solid")
        red_font = Font(name="Calibri", size=10, bold=True, color="9C0006")

        green_fill = PatternFill(start_color="C6EFCE", end_color="C6EFCE", fill_type="solid")
        green_font = Font(name="Calibri", size=10, color="006100")

        # Row 1: Group Headers
        ws1.row_dimensions[1].height = 24
        for group_name, start_col, end_col in HEADER_GROUPS:
            if start_col == end_col:
                ws1.cell(row=1, column=start_col, value=group_name)
            else:
                ws1.merge_cells(start_row=1, start_column=start_col, end_row=1, end_column=end_col)
                ws1.cell(row=1, column=start_col, value=group_name)

            if group_name == "run_summary":
                grp_fill = fill_tier1_run
            elif group_name == "Parquet status":
                grp_fill = fill_tier1_parquet
            else:
                grp_fill = fill_tier1_dq

            for c in range(start_col, end_col + 1):
                cur_cell = ws1.cell(row=1, column=c)
                cur_cell.fill = grp_fill
                cur_cell.font = font_tier1
                cur_cell.alignment = align_center
                cur_cell.border = thin_border

        # Row 2: Sub-headers
        ws1.row_dimensions[2].height = 20
        for col_idx, col_name in enumerate(HEADER_COLUMNS, start=1):
            cell = ws1.cell(row=2, column=col_idx, value=col_name)
            cell.font = font_tier2
            cell.fill = fill_tier2
            cell.alignment = align_center
            cell.border = thin_border

        ws1.freeze_panes = "A3"

        # Row 3+: Data Rows
        row_num = 3
        for res in self.results:
            ws1.row_dimensions[row_num].height = 20
            row_dict = res.to_row_dict()

            row_values = [
                row_dict["started"],
                row_dict["finished"],
                row_dict["seconds"],
                row_dict["zone"],
                row_dict["phase"],
                row_dict["cycle"],
                row_dict["upc"],
                row_dict["status"],
                row_dict["tables"],
                row_dict["rows"],
                row_dict["dq_pass"],
                row_dict["dq_warn"],
                row_dict["dq_fail"],
                row_dict["dq_skip"],
                row_dict["error"],
                row_dict["18 parquets"],
                row_dict["Missing parquets"],
                row_dict["status_dq"],
                row_dict["fail_count"],
                row_dict["section"],
                row_dict["check"],
                row_dict["scope"],
                row_dict["detail"],
            ]

            for col_idx, val in enumerate(row_values, start=1):
                cell = ws1.cell(row=row_num, column=col_idx, value=val)
                cell.font = Font(name="Calibri", size=10)
                cell.border = thin_border

                if col_idx in [1, 2, 3, 4, 5, 6, 8, 9, 10, 11, 12, 13, 14, 16, 18, 19]:
                    cell.alignment = align_center
                else:
                    cell.alignment = align_left

                # Column 16: '18 parquets'
                if col_idx == 16:
                    if str(val).strip().upper() == "NO":
                        cell.fill = red_fill
                        cell.font = red_font
                    elif str(val).strip().upper() == "YES":
                        cell.fill = green_fill
                        cell.font = green_font

                # Column 17: 'Missing parquets'
                if col_idx == 17:
                    if str(val).strip() == "None":
                        cell.fill = green_fill
                        cell.font = green_font
                    else:
                        cell.fill = red_fill
                        cell.font = red_font

                # Column 18: dq_report status
                if col_idx == 18:
                    if str(val).strip().upper() == "FAIL":
                        cell.fill = red_fill
                        cell.font = red_font
                    elif str(val).strip().upper() == "PASS":
                        cell.fill = green_fill
                        cell.font = green_font

                # Column 8: run_summary status
                if col_idx == 8 and str(val).strip().upper() in ["NOT_FOUND", "ERROR", "FAILED", "FAILURE", "MISSING_LOG"]:
                    cell.fill = red_fill
                    cell.font = red_font

            row_num += 1

        # Auto-adjust column widths on Sheet 1
        for col in ws1.columns:
            max_len = 0
            col_letter = get_column_letter(col[0].column)
            for cell in col:
                if cell.row == 1:
                    continue
                v_str = str(cell.value or "")
                if len(v_str) > max_len:
                    max_len = len(v_str)
            ws1.column_dimensions[col_letter].width = min(max(max_len + 3, 12), 65)

        # ------------------------------------------------------------------
        # Sheet 2: Bronze_Silver_Issues (Detailed Issue Diagnosis Report)
        # ------------------------------------------------------------------
        ws2 = wb.create_sheet(title="Bronze_Silver_Issues")
        ws2.append(ISSUE_REPORT_HEADERS)

        for col_idx in range(1, len(ISSUE_REPORT_HEADERS) + 1):
            cell = ws2.cell(row=1, column=col_idx)
            cell.fill = fill_tier2
            cell.font = Font(name="Calibri", size=11, bold=True, color="000000")
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            cell.border = thin_border

        for row_data in self.issue_rows:
            ws2.append([row_data.get(col_key, "") for col_key in ISSUE_REPORT_COLUMNS])

        widths = [8, 8, 8, 22, 14, 9, 42, 10, 48, 10, 12, 75]
        for idx, width in enumerate(widths, start=1):
            ws2.column_dimensions[get_column_letter(idx)].width = width

        for row in ws2.iter_rows(min_row=2, max_row=ws2.max_row):
            for cell in row:
                cell.font = Font(name="Calibri", size=10)
                cell.alignment = Alignment(vertical="top", wrap_text=True)
                cell.border = thin_border

        ws2.freeze_panes = "A2"
        if ws2.max_row >= 1 and ws2.max_column >= 1:
            ws2.auto_filter.ref = ws2.dimensions

        return wb

    def save_excel(self, output_path: str) -> str:
        """Save workbook to a file path."""
        p = Path(output_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        wb = self.build_excel_workbook()
        wb.save(str(p))
        logger.info(f"Consolidated Excel report saved to {p}")
        return str(p)

    def get_excel_bytes(self) -> bytes:
        """Return Excel workbook as in-memory bytes."""
        wb = self.build_excel_workbook()
        stream = io.BytesIO()
        wb.save(stream)
        stream.seek(0)
        return stream.getvalue()
