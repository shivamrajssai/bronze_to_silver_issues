from __future__ import annotations

from dataclasses import dataclass
import logging
from pathlib import Path
from typing import Dict, List, Optional

from .s3_service import S3Service, parse_s3_uri

logger = logging.getLogger(__name__)


@dataclass
class SurveySpec:
    zone: Optional[str]
    phase: str
    cycle: str
    upc: str
    raw_line: str = ""

    @property
    def display_name(self) -> str:
        z = self.zone or "?"
        return f"Zone={z}/Phase={self.phase}/Cycle={self.cycle}/UPC={self.upc}"


@dataclass
class ResolvedSurvey:
    spec: SurveySpec
    resolved_zone: Optional[str]
    full_prefix: str
    found_in_s3: bool
    discovery_method: str = "direct"  # 'direct', 'candidate_search', 'master_project', 'not_found', 'error'
    discovery_error: str = ""


class SurveyFinder:
    """Discovers and resolves surveys in S3."""

    def __init__(
        self,
        s3_service: S3Service,
        base_prefix: str,
        candidate_zones: List[str],
        prefix_template: str = "Zone={zone}/Phase={phase}/Cycle={cycle}/UPC={upc}/",
        master_upc_map: Optional[Dict[str, str]] = None,
    ):
        self.s3_service = s3_service
        self.base_prefix = base_prefix.rstrip("/") + "/"
        self.candidate_zones = candidate_zones
        self.prefix_template = prefix_template
        self.master_upc_map = master_upc_map or {}
        self.bucket, self.root_key = parse_s3_uri(self.base_prefix)

    @staticmethod
    def parse_batch_file(file_path: str) -> List[SurveySpec]:
        """Parse batch .txt file containing surveys into a list of SurveySpec."""
        path = Path(file_path)
        if not path.is_file():
            raise FileNotFoundError(f"Batch file not found: {file_path}")

        lines = path.read_text(encoding="utf-8-sig").splitlines()
        surveys: List[SurveySpec] = []

        for line_no, raw_line in enumerate(lines, start=1):
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue

            if "," in line:
                parts = [p.strip() for p in line.split(",")]
            elif "\t" in line:
                parts = [p.strip() for p in line.split("\t")]
            else:
                parts = line.split()

            lower_parts = [p.lower() for p in parts]
            if "upc" in lower_parts:
                logger.debug(f"Skipping header line at line {line_no}: {line}")
                continue

            if len(parts) == 6:
                zone, phase, cycle, upc = parts[2], parts[3], parts[4], parts[5]
                zone_val = zone if zone != "" else None
                surveys.append(SurveySpec(zone=zone_val, phase=phase, cycle=cycle, upc=upc, raw_line=line))
            elif len(parts) == 4:
                zone, phase, cycle, upc = parts[0], parts[1], parts[2], parts[3]
                zone_val = zone if zone != "" else None
                surveys.append(SurveySpec(zone=zone_val, phase=phase, cycle=cycle, upc=upc, raw_line=line))
            elif len(parts) == 3:
                phase, cycle, upc = parts[0], parts[1], parts[2]
                surveys.append(SurveySpec(zone=None, phase=phase, cycle=cycle, upc=upc, raw_line=line))
            else:
                logger.warning(f"Line {line_no} does not have 3, 4, or 6 fields ({line}), skipping.")

        return surveys

    def build_prefix(self, zone: str, phase: str, cycle: str, upc: str) -> str:
        """Construct full S3 prefix for given survey attributes."""
        rel_prefix = self.prefix_template.format(zone=zone, phase=phase, cycle=cycle, upc=upc)
        full_prefix = (self.root_key.rstrip("/") + "/" + rel_prefix).lstrip("/")
        return full_prefix

    @staticmethod
    def get_upc_variants(upc: str) -> List[str]:
        """Return candidate UPC strings, handling both slash and underscore formats."""
        variants = [upc]
        if "/" in upc:
            underscore_variant = upc.replace("/", "_")
            if underscore_variant not in variants:
                variants.append(underscore_variant)
        elif "_" in upc:
            slash_variant = upc.replace("_", "/")
            if slash_variant not in variants:
                variants.append(slash_variant)
        return variants

    def resolve_survey(self, survey: SurveySpec) -> ResolvedSurvey:
        """Resolve a single survey against S3."""
        upc_variants = self.get_upc_variants(survey.upc)

        try:
            # Case 1: Zone explicitly provided
            if survey.zone:
                for u in upc_variants:
                    prefix = self.build_prefix(survey.zone, survey.phase, survey.cycle, u)
                    if self.s3_service.prefix_exists(self.bucket, prefix):
                        return ResolvedSurvey(
                            spec=survey,
                            resolved_zone=survey.zone,
                            full_prefix=prefix,
                            found_in_s3=True,
                            discovery_method="direct",
                        )
                logger.info(f"Survey {survey.display_name} not found in given zone {survey.zone}. Searching candidates...")

            # Case 2: Check master UPC mapping if available
            for u in upc_variants:
                if u in self.master_upc_map:
                    mapped_zone = self.master_upc_map[u]
                    for u_variant in upc_variants:
                        prefix = self.build_prefix(mapped_zone, survey.phase, survey.cycle, u_variant)
                        if self.s3_service.prefix_exists(self.bucket, prefix):
                            return ResolvedSurvey(
                                spec=survey,
                                resolved_zone=mapped_zone,
                                full_prefix=prefix,
                                found_in_s3=True,
                                discovery_method="master_project",
                            )

            # Case 3: Auto-discovery across candidate zones
            for candidate_zone in self.candidate_zones:
                if candidate_zone == survey.zone:
                    continue
                for u in upc_variants:
                    prefix = self.build_prefix(candidate_zone, survey.phase, survey.cycle, u)
                    if self.s3_service.prefix_exists(self.bucket, prefix):
                        return ResolvedSurvey(
                            spec=survey,
                            resolved_zone=candidate_zone,
                            full_prefix=prefix,
                            found_in_s3=True,
                            discovery_method="candidate_search",
                        )

            # Case 4: Not found anywhere
            fallback_zone = survey.zone or (self.candidate_zones[0] if self.candidate_zones else "B")
            fallback_prefix = self.build_prefix(fallback_zone, survey.phase, survey.cycle, survey.upc)
            return ResolvedSurvey(
                spec=survey,
                resolved_zone=survey.zone,
                full_prefix=fallback_prefix,
                found_in_s3=False,
                discovery_method="not_found",
            )
        except Exception as exc:
            fallback_zone = survey.zone or (self.candidate_zones[0] if self.candidate_zones else "B")
            fallback_prefix = self.build_prefix(fallback_zone, survey.phase, survey.cycle, survey.upc)
            return ResolvedSurvey(
                spec=survey,
                resolved_zone=survey.zone,
                full_prefix=fallback_prefix,
                found_in_s3=False,
                discovery_method="error",
                discovery_error=str(exc),
            )
