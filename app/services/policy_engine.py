from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal
import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from app.services.security_gate import redact_secrets, scan_dangerous_sinks

if TYPE_CHECKING:
    from app.services.modernizer import ModernizationReport


DEFAULT_BASELINE_POLICY_YAML = """# BaseLineX Policy-as-Code Gate (.baselinex.yml)
max_complexity_increase_pct: 0.0
min_maintainability_score: 65.0
min_type_coverage_pct: 50.0
block_high_severity_sinks: true
require_zero_leaked_secrets: true
"""


class PolicyParseError(Exception):
    """Typed .baselinex.yml parsing or schema validation error mapped to HTTP 400."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


class PolicyConfig(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    max_complexity_increase_pct: float = Field(default=0.0, ge=-100.0, le=10000.0)
    min_maintainability_score: float = Field(default=65.0, ge=0.0, le=100.0)
    min_type_coverage_pct: float = Field(default=50.0, ge=0.0, le=100.0)
    block_high_severity_sinks: bool = True
    require_zero_leaked_secrets: bool = True

    @field_validator(
        "max_complexity_increase_pct",
        "min_maintainability_score",
        "min_type_coverage_pct",
        mode="before",
    )
    @classmethod
    def _coerce_strict_int_to_float(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("Boolean is not valid for numeric policy threshold.")
        if isinstance(value, int):
            return float(value)
        return value


class PolicyViolation(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    rule: str
    severity: Literal["BLOCKING", "WARNING"] = "BLOCKING"
    message: str
    actual: str = ""
    threshold: str = ""


class PolicyEvaluation(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    passed: bool
    policy: PolicyConfig
    violations: list[PolicyViolation] = Field(default_factory=list)


def parse_policy_yaml(policy_yaml: str) -> PolicyConfig:
    """Parse and strictly validate a `.baselinex.yml` Policy-as-Code document."""
    if not policy_yaml or not policy_yaml.strip():
        raise PolicyParseError(400, "Invalid .baselinex.yml: policy YAML cannot be empty.")

    try:
        loaded = yaml.safe_load(policy_yaml)
    except yaml.YAMLError as exc:
        raise PolicyParseError(400, f"Invalid .baselinex.yml YAML syntax: {exc}") from exc

    if not isinstance(loaded, dict):
        raise PolicyParseError(
            400,
            "Invalid .baselinex.yml: top-level YAML document must be a key-value mapping.",
        )

    for key in loaded:
        if not isinstance(key, str):
            raise PolicyParseError(
                400,
                f"Invalid .baselinex.yml: policy keys must be strings (got {type(key).__name__}).",
            )

    try:
        return PolicyConfig.model_validate(loaded)
    except ValidationError as exc:
        first = exc.errors()[0] if exc.errors() else {}
        loc = ".".join(str(p) for p in first.get("loc", ())) or "policy"
        msg = first.get("msg", "validation failed")
        raise PolicyParseError(
            400,
            f"Invalid .baselinex.yml schema at '{loc}': {msg}",
        ) from exc


def evaluate_policy(report: ModernizationReport, policy: PolicyConfig) -> PolicyEvaluation:
    """Evaluate a ModernizationReport against hard enterprise Policy-as-Code compliance rules."""
    violations: list[PolicyViolation] = []
    scorecard = report.quality_scorecard

    if scorecard is not None:
        if scorecard.complexity_delta_pct > policy.max_complexity_increase_pct:
            violations.append(
                PolicyViolation(
                    rule="max_complexity_increase_pct",
                    severity="BLOCKING",
                    message=(
                        f"Cyclomatic complexity increased by {scorecard.complexity_delta_pct:+.1f}% "
                        f"(exceeds max allowed {policy.max_complexity_increase_pct:+.1f}%)."
                    ),
                    actual=f"{scorecard.complexity_delta_pct:+.1f}%",
                    threshold=f"<= {policy.max_complexity_increase_pct:+.1f}%",
                )
            )

        if scorecard.after_maintainability < policy.min_maintainability_score:
            violations.append(
                PolicyViolation(
                    rule="min_maintainability_score",
                    severity="BLOCKING",
                    message=(
                        f"Modernized maintainability score {scorecard.after_maintainability:.1f} "
                        f"is below policy minimum {policy.min_maintainability_score:.1f}."
                    ),
                    actual=f"{scorecard.after_maintainability:.1f}",
                    threshold=f">= {policy.min_maintainability_score:.1f}",
                )
            )

        if scorecard.after_type_coverage_pct < policy.min_type_coverage_pct:
            violations.append(
                PolicyViolation(
                    rule="min_type_coverage_pct",
                    severity="BLOCKING",
                    message=(
                        f"Modernized type coverage {scorecard.after_type_coverage_pct:.1f}% "
                        f"is below policy minimum {policy.min_type_coverage_pct:.1f}%."
                    ),
                    actual=f"{scorecard.after_type_coverage_pct:.1f}%",
                    threshold=f">= {policy.min_type_coverage_pct:.1f}%",
                )
            )

    if policy.block_high_severity_sinks:
        seen_sinks: set[tuple[int, str]] = set()
        for finding in report.security_findings:
            if finding.category == "dangerous_sink" and finding.severity == "HIGH":
                seen_sinks.add((finding.line, finding.rule_id))
        for finding in scan_dangerous_sinks(report.modernized_code, report.file_path):
            if finding.severity == "HIGH":
                seen_sinks.add((finding.line, finding.rule_id))

        if seen_sinks:
            labels = ", ".join(f"{rule}@L{line}" for line, rule in sorted(seen_sinks))
            violations.append(
                PolicyViolation(
                    rule="block_high_severity_sinks",
                    severity="BLOCKING",
                    message=(
                        f"Blocked {len(seen_sinks)} HIGH-severity dangerous sink(s): {labels}."
                    ),
                    actual=f"{len(seen_sinks)} high sink(s)",
                    threshold="0 high sinks",
                )
            )

    if policy.require_zero_leaked_secrets:
        output_artifacts = "\n".join(
            [
                report.modernized_code,
                report.characterization_tests,
                report.module_summary,
                *report.migration_notes,
                report.parity.baseline_stdout,
                report.parity.modernized_stdout,
            ]
        )
        _, _, leaked_findings = redact_secrets(output_artifacts, report.file_path)
        if leaked_findings:
            rules = ", ".join(sorted({f.rule_id for f in leaked_findings}))
            violations.append(
                PolicyViolation(
                    rule="require_zero_leaked_secrets",
                    severity="BLOCKING",
                    message=(
                        f"Detected {len(leaked_findings)} unmasked credential(s) in modernization artifacts ({rules})."
                    ),
                    actual=f"{len(leaked_findings)} secret(s)",
                    threshold="0 leaked secrets",
                )
            )

    return PolicyEvaluation(
        passed=len(violations) == 0,
        policy=policy,
        violations=violations,
    )
