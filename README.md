# bronze_to_silver_issues

Consolidated, read-only Bronze-to-Silver monitoring, 18-Parquet filename validation, Data Quality analysis, and automated issue diagnosis tool.

This repository merges:
- **Primary (`bronze_to_silver_log_check-main`):** Survey discovery in Silver S3, `run_summary.csv` & `dq_report.csv` parsing, and exact 18-Parquet validation.
- **Secondary (`issues_in_silver_population-main`):** Parallel Bronze S3 (`Source=NSV` & `Source=NSV_Backup`) inspection and plain-language (ASD-STE100 style) issue diagnosis.

## Repository Structure

```text
bronze_to_silver_issues/
├── .github/workflows/ci.yml
├── batch/
│   └── all_surveys.txt          # 697 surveys (zone,phase,cycle,upc)
├── config/
│   └── config.yaml              # Silver & Bronze S3 paths and execution settings
├── src/bronze_to_silver_issues/
│   ├── __init__.py
│   ├── cli.py                   # Unified entry point & execution summary
│   ├── config.py                # Config loader & canonical 18-Parquet list
│   ├── issue_investigator.py    # Bronze S3 inspection & ASD-STE100 explanations
│   ├── log_parser.py            # run_summary, 18-Parquet & dq_report parser
│   ├── report_builder.py        # Single .xlsx builder (2 worksheets, no CSVs)
│   ├── s3_service.py            # Shared read-only S3 client & listing helpers
│   ├── survey_finder.py         # Zone/UPC discovery & batch parser
│   └── utils.py                 # Logging setup
├── tests/
├── main.py
├── pyproject.toml
├── requirements.txt
└── README.md
```

## Setup (Ubuntu / AWS EC2)

```bash
git clone <your-repo-url> bronze_to_silver_issues
cd bronze_to_silver_issues
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
pip install -e .
```

Configure AWS credentials via IAM role, `aws configure`, or standard `AWS_*` environment variables (read-only `s3:ListBucket` and `s3:GetObject` permissions).

## Execution

Run the full consolidated workflow (all 697 surveys in `batch/all_surveys.txt`):

```bash
python main.py
```

Optional flags:

```bash
# Specify a custom batch file
python main.py --batch-file batch/all_surveys.txt

# Offline dry-run verification (no AWS credentials required)
python main.py --dry-run
```

## Output Workbook

Each execution generates **one Excel workbook (`.xlsx`)** directly in S3 at `s3://dhms-new-stgae/DHMS/NSV/Silver/logs check/<batch_stem>.xlsx` (no local `output/` folder or CSV files are produced) containing **two worksheets**:

1. **`Survey Logs Check`** (Primary Monitoring Report):
   - `run_summary` (15 columns): `started`, `finished`, `seconds`, `zone`, `phase`, `cycle`, `upc`, `status`, `tables`, `rows`, `dq_pass`, `dq_warn`, `dq_fail`, `dq_skip`, `error`
   - `Parquet status` (2 columns): `18 parquets`, `Missing parquets` (`None`, comma-separated missing filenames, or `S3_ERROR: ...`)
   - `dq_report` (6 columns): `status`, `fail_count`, `section`, `check`, `scope`, `detail`
2. **`Bronze_Silver_Issues`** (Detailed Issue Diagnosis Report):
   - 12 columns: `zone`, `phase`, `cycle`, `upc`, `status`, `tables`, `18 parquets`, `dq_fail`, `error`, `status`, `fail_count`, `Issue explanation`
   - Uses plain, controlled English (ASD-STE100 style) in `{ Issue 1 : ..., Issue 2 : ... }` format.

## Running Tests

```bash
pytest
```
