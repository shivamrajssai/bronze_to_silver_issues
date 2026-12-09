from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional

import yaml


DEFAULT_BRONZE_RAW_ROOT = (
    "s3://nhai-dhms-uat/nsv-extracted-bronze-layer//unity-catalog/"
    "7474657023733156/__unitystorage/catalogs/"
    "55f24056-457d-4fa3-8b3e-37e087c38424/volumes/"
    "c64fa424-f253-41fb-88aa-7cc7169eea13/final_bronze_output"
)

# Canonical list of the 18 expected Silver Parquet files shared by monitoring and diagnosis.
EXPECTED_PARQUET_FILES: tuple[str, ...] = (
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


@dataclass
class S3Config:
    base_prefix: str = "s3://dhms-new-stgae/DHMS/NSV/Silver/"
    candidate_zones: List[str] = field(default_factory=lambda: ["B", "A", "C", "D", "E"])
    prefix_template: str = "Zone={zone}/Phase={phase}/Cycle={cycle}/UPC={upc}/"
    run_summary_rel_path: str = "dlm_logs/run_summary.csv"
    parquet_dir_rel_path: str = "dlm_kpi_new/"
    dq_report_rel_path: str = "dlm_logs/dq_report.csv"
    expected_parquet_count: int = len(EXPECTED_PARQUET_FILES)
    output_folder_name: str = "logs check"
    master_upc_project_path: str = ""
    bronze_raw_root: str = DEFAULT_BRONZE_RAW_ROOT
    bronze_root: str = ""
    bronze_nsv_root: str = ""
    bronze_nsv_backup_root: str = ""

    @property
    def resolved_bronze_root(self) -> str:
        return os.environ.get("BRONZE_S3_ROOT") or self.bronze_root or os.environ.get("RAW_S3_ROOT") or self.bronze_raw_root

    @property
    def resolved_bronze_nsv_root(self) -> str:
        return os.environ.get("BRONZE_NSV_ROOT") or self.bronze_nsv_root or f"{self.resolved_bronze_root.rstrip('/')}/Source=NSV"

    @property
    def resolved_bronze_backup_root(self) -> str:
        return os.environ.get("BRONZE_NSV_BACKUP_ROOT") or self.bronze_nsv_backup_root or f"{self.resolved_bronze_root.rstrip('/')}/Source=NSV_Backup"


@dataclass
class ExecutionConfig:
    recommended_batch_size: int = 697
    s3_timeout_seconds: int = 30
    diagnosis_workers: int = 8
    local_output_dir: str = "output"


@dataclass
class AppConfig:
    s3: S3Config = field(default_factory=S3Config)
    execution: ExecutionConfig = field(default_factory=ExecutionConfig)

    @classmethod
    def load_from_yaml(cls, yaml_path: Optional[str] = None) -> AppConfig:
        """Load configuration from YAML file or return defaults."""
        config = cls()
        if not yaml_path:
            potential_paths = [
                Path("config/config.yaml"),
                Path(__file__).resolve().parent.parent.parent / "config" / "config.yaml",
            ]
            for p in potential_paths:
                if p.is_file():
                    yaml_path = str(p)
                    break

        if yaml_path and os.path.exists(yaml_path):
            with open(yaml_path, "r", encoding="utf-8") as f:
                data = yaml.safe_load(f) or {}

            s3_data = data.get("s3", {}) or {}
            exec_data = data.get("execution", {}) or {}

            config.s3 = S3Config(
                base_prefix=s3_data.get("base_prefix", config.s3.base_prefix),
                candidate_zones=s3_data.get("candidate_zones", config.s3.candidate_zones),
                prefix_template=s3_data.get("prefix_template", config.s3.prefix_template),
                run_summary_rel_path=s3_data.get("run_summary_rel_path", config.s3.run_summary_rel_path),
                parquet_dir_rel_path=s3_data.get("parquet_dir_rel_path", config.s3.parquet_dir_rel_path),
                dq_report_rel_path=s3_data.get("dq_report_rel_path", config.s3.dq_report_rel_path),
                expected_parquet_count=int(s3_data.get("expected_parquet_count", config.s3.expected_parquet_count)),
                output_folder_name=s3_data.get("output_folder_name", config.s3.output_folder_name),
                master_upc_project_path=s3_data.get("master_upc_project_path", config.s3.master_upc_project_path),
                bronze_raw_root=s3_data.get("bronze_raw_root", config.s3.bronze_raw_root),
                bronze_root=s3_data.get("bronze_root", config.s3.bronze_root),
                bronze_nsv_root=s3_data.get("bronze_nsv_root", config.s3.bronze_nsv_root),
                bronze_nsv_backup_root=s3_data.get("bronze_nsv_backup_root", config.s3.bronze_nsv_backup_root),
            )

            config.execution = ExecutionConfig(
                recommended_batch_size=int(exec_data.get("recommended_batch_size", config.execution.recommended_batch_size)),
                s3_timeout_seconds=int(exec_data.get("s3_timeout_seconds", config.execution.s3_timeout_seconds)),
                diagnosis_workers=int(exec_data.get("diagnosis_workers", config.execution.diagnosis_workers)),
                local_output_dir=exec_data.get("local_output_dir", config.execution.local_output_dir),
            )

        return config
