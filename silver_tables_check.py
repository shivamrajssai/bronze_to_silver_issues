#!/usr/bin/env python3
"""Single-file Silver 18-Parquet matrix checker for all 697 surveys.

Reads `batch/all_surveys.txt`, checks `dlm_kpi_new/*.parquet` in Silver S3 for each
survey (with Zone/UPC auto-discovery), and uploads `silver_tables.xlsx` directly to
`s3://dhms-new-stgae/DHMS/NSV/Silver/logs check/silver_tables.xlsx`.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import io
from pathlib import Path
import sys
import time
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlparse

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError, NoCredentialsError
import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

SILVER_BASE_PREFIX = "s3://dhms-new-stgae/DHMS/NSV/Silver/"
OUTPUT_S3_URI = "s3://dhms-new-stgae/DHMS/NSV/Silver/logs check/silver_tables.xlsx"
CANDIDATE_ZONES = ["B", "A", "C", "D", "E"]
PARQUET_DIR_REL = "dlm_kpi_new/"

EXPECTED_PARQUETS: Tuple[str, ...] = (
    "geometry_child.parquet",
    "geometry_parent.parquet",
    "master_chainage.parquet",
    "master_cracking_1000m_lane.parquet",
    "master_cracking_10m.parquet",
    "master_cracking_as_per_ca.parquet",
    "master_pothole.parquet",
    "master_ravelling_1000m_lane.parquet",
    "master_ravelling_10m.parquet",
    "master_ravelling.parquet",
    "master_roughness_1000m_lane.parquet",
    "master_roughness_as_per_ca.parquet",
    "master_roughness_child_10m.parquet",
    "master_roughness_parent.parquet",
    "master_rutting_1000m_lane.parquet",
    "master_rutting_as_per_ca.parquet",
    "master_rutting_child_10m.parquet",
    "master_rutting_parent.parquet",
)


def parse_s3_uri(uri: str) -> Tuple[str, str]:
    parsed = urlparse(uri)
    return parsed.netloc, parsed.path.lstrip("/")


def read_batch_surveys(batch_path: Path) -> List[Tuple[str, str, str, str]]:
    """Read (zone, phase, cycle, upc) rows from batch/all_surveys.txt."""
    if not batch_path.is_file():
        raise FileNotFoundError(f"Batch file not found: {batch_path}")

    surveys: List[Tuple[str, str, str, str]] = []
    for raw_line in batch_path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if "," in line:
            parts = [p.strip() for p in line.split(",")]
        elif "\t" in line:
            parts = [p.strip() for p in line.split("\t")]
        else:
            parts = line.split()

        if any(p.lower() == "upc" for p in parts):
            continue

        if len(parts) == 6:
            surveys.append((parts[2], parts[3], parts[4], parts[5]))
        elif len(parts) == 4:
            surveys.append((parts[0], parts[1], parts[2], parts[3]))
        elif len(parts) == 3:
            surveys.append(("", parts[0], parts[1], parts[2]))
    return surveys


def upc_variants(upc: str) -> List[str]:
    variants = [upc]
    if "/" in upc:
        variants.append(upc.replace("/", "_"))
    elif "_" in upc:
        variants.append(upc.replace("_", "/"))
    return list(dict.fromkeys(variants))


def prefix_exists(s3_client, bucket: str, prefix: str) -> bool:
    resp = s3_client.list_objects_v2(Bucket=bucket, Prefix=prefix, MaxKeys=1)
    return resp.get("KeyCount", 0) > 0


def list_parquet_names(s3_client, bucket: str, prefix: str) -> set[str]:
    names: set[str] = set()
    paginator = s3_client.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
        for obj in page.get("Contents", []):
            key = obj.get("Key", "")
            if key.lower().endswith(".parquet"):
                names.add(key.rsplit("/", 1)[-1].lower())
    return names


def check_one_survey(
    s3_client,
    bucket: str,
    root_key: str,
    idx: int,
    zone: str,
    phase: str,
    cycle: str,
    upc: str,
) -> Tuple[int, Dict[str, object]]:
    """Resolve survey in Silver S3 and return presence flags (1/0) for all 18 Parquets."""
    base = root_key.rstrip("/")
    u_vars = upc_variants(upc)
    zones_to_try = ([zone] if zone else []) + [z for z in CANDIDATE_ZONES if z != zone]

    resolved_zone = zone
    resolved_prefix: Optional[str] = None

    try:
        for z in zones_to_try:
            for u in u_vars:
                cand = f"{base}/Zone={z}/Phase={phase}/Cycle={cycle}/UPC={u}/".lstrip("/")
                if prefix_exists(s3_client, bucket, cand):
                    resolved_zone = z
                    resolved_prefix = cand
                    break
            if resolved_prefix:
                break

        present = (
            list_parquet_names(s3_client, bucket, f"{resolved_prefix}{PARQUET_DIR_REL}")
            if resolved_prefix
            else set()
        )
        flags = [1 if name.lower() in present else 0 for name in EXPECTED_PARQUETS]
        all_18 = "YES" if all(f == 1 for f in flags) else "NO"
    except (ClientError, BotoCoreError) as exc:
        print(f"WARN [{idx}] {zone}/{phase}/{cycle}/{upc}: S3 error: {exc}", file=sys.stderr)
        flags = [0] * len(EXPECTED_PARQUETS)
        all_18 = "NO"

    return idx, {
        "zone": resolved_zone,
        "phase": phase,
        "cycle": cycle,
        "upc": upc,
        "all_18": all_18,
        "flags": flags,
    }


def build_excel_bytes(rows: List[Dict[str, object]]) -> bytes:
    """Build formatted silver_tables.xlsx in memory."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Silver Tables"

    navy_fill = PatternFill("solid", start_color="1F4E78", end_color="1F4E78")
    blue_fill = PatternFill("solid", start_color="2F5597", end_color="2F5597")
    dark_fill = PatternFill("solid", start_color="203764", end_color="203764")
    sub_fill = PatternFill("solid", start_color="D9E1F2", end_color="D9E1F2")

    red_fill = PatternFill("solid", start_color="FFC7CE", end_color="FFC7CE")
    red_font = Font(name="Calibri", size=10, bold=True, color="9C0006")
    green_fill = PatternFill("solid", start_color="C6EFCE", end_color="C6EFCE")
    green_font = Font(name="Calibri", size=10, color="006100")

    tier1_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    tier2_font = Font(name="Calibri", size=10, bold=True, color="000000")
    data_font = Font(name="Calibri", size=10)

    thin = Side(border_style="thin", color="BFBFBF")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    center = Alignment(horizontal="center", vertical="center", wrap_text=True)

    # Row 1: Group Headers -> Survey (A1:D1), Parquet status (E1), 1..18 (F1:W1)
    ws.row_dimensions[1].height = 24
    ws.merge_cells("A1:D1")
    ws["A1"] = "Survey"
    ws["E1"] = "Parquet status"
    for c in range(1, 5):
        cell = ws.cell(row=1, column=c)
        cell.fill = navy_fill
        cell.font = tier1_font
        cell.alignment = center
        cell.border = border

    e1 = ws.cell(row=1, column=5)
    e1.fill = blue_fill
    e1.font = tier1_font
    e1.alignment = center
    e1.border = border

    for i in range(1, 19):
        col = 5 + i
        cell = ws.cell(row=1, column=col, value=i)
        cell.fill = dark_fill
        cell.font = tier1_font
        cell.alignment = center
        cell.border = border

    # Row 2: Sub-headers
    ws.row_dimensions[2].height = 28
    subheaders = ["zone", "phase", "cycle", "upc", "18 parquets", *EXPECTED_PARQUETS]
    for col_idx, name in enumerate(subheaders, start=1):
        cell = ws.cell(row=2, column=col_idx, value=name)
        cell.fill = sub_fill
        cell.font = tier2_font
        cell.alignment = center
        cell.border = border

    # Row 3+: Data rows
    for r_idx, row in enumerate(rows, start=3):
        vals = [row["zone"], row["phase"], row["cycle"], row["upc"], row["all_18"], *row["flags"]]
        for col_idx, val in enumerate(vals, start=1):
            cell = ws.cell(row=r_idx, column=col_idx, value=val)
            cell.font = data_font
            cell.alignment = center
            cell.border = border

            if col_idx == 5:
                if val == "YES":
                    cell.fill = green_fill
                    cell.font = green_font
                else:
                    cell.fill = red_fill
                    cell.font = red_font
            elif col_idx >= 6:
                if val == 0:
                    cell.fill = red_fill
                    cell.font = red_font
                else:
                    cell.fill = green_fill
                    cell.font = green_font

    ws.freeze_panes = "A3"
    ws.auto_filter.ref = f"A2:{get_column_letter(len(subheaders))}{len(rows) + 2}"

    for col_idx, name in enumerate(subheaders, start=1):
        col_letter = get_column_letter(col_idx)
        if col_idx <= 3:
            ws.column_dimensions[col_letter].width = 10
        elif col_idx == 4:
            ws.column_dimensions[col_letter].width = 22
        elif col_idx == 5:
            ws.column_dimensions[col_letter].width = 14
        else:
            ws.column_dimensions[col_letter].width = max(len(name) + 3, 14)

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def main() -> int:
    parser = argparse.ArgumentParser(description="Check 18 Silver Parquet tables and upload silver_tables.xlsx to S3.")
    default_batch = Path(__file__).resolve().parent / "batch" / "all_surveys.txt"
    parser.add_argument("--batch-file", default=str(default_batch))
    parser.add_argument("--workers", type=int, default=12)
    args = parser.parse_args()

    t0 = time.monotonic()
    surveys = read_batch_surveys(Path(args.batch_file))
    print(f"Loaded {len(surveys)} surveys from {args.batch_file}")

    silver_bucket, silver_root = parse_s3_uri(SILVER_BASE_PREFIX)
    out_bucket, out_key = parse_s3_uri(OUTPUT_S3_URI)

    s3 = boto3.client("s3", config=Config(retries={"mode": "standard", "max_attempts": 5}))

    ordered_rows: List[Optional[Dict[str, object]]] = [None] * len(surveys)
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        futures = [
            pool.submit(check_one_survey, s3, silver_bucket, silver_root, i, z, p, c, u)
            for i, (z, p, c, u) in enumerate(surveys)
        ]
        for fut in as_completed(futures):
            idx, row_data = fut.result()
            ordered_rows[idx] = row_data

    rows = [r for r in ordered_rows if r is not None]
    yes_count = sum(1 for r in rows if r["all_18"] == "YES")
    no_count = len(rows) - yes_count

    excel_bytes = build_excel_bytes(rows)
    s3.put_object(
        Bucket=out_bucket,
        Key=out_key,
        Body=excel_bytes,
        ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )

    elapsed = time.monotonic() - t0
    print(f"Completed in {elapsed:.2f}s | Total={len(rows)} | All 18 YES={yes_count} | Missing NO={no_count}")
    print(f"Uploaded to: {OUTPUT_S3_URI}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except NoCredentialsError:
        print("ERROR: AWS credentials not found.", file=sys.stderr)
        sys.exit(1)
