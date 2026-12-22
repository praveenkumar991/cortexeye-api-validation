"""Result models and report formatting."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from itertools import chain
from pathlib import Path
from typing import Any, Literal

Status = Literal["pass", "fail", "warn"]

STATUS_LABELS: dict[str, str] = {"pass": "PASS", "fail": "FAIL", "warn": "WARN"}
_STATUS_SEVERITY = {"pass": 0, "warn": 1, "fail": 2}


def worst_status(statuses: Iterable[str]) -> Status:
    """Return the most severe status among ``statuses`` ("pass" when there are none)."""
    known = [status for status in statuses if status in _STATUS_SEVERITY]
    return max(known, key=_STATUS_SEVERITY.__getitem__, default="pass")


@dataclass(frozen=True)
class CheckResult:
    name: str
    status: Status
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "status": self.status, "detail": self.detail}


@dataclass
class ScenarioResult:
    name: str
    checks: list[CheckResult] = field(default_factory=list)
    duration_ms: float = 0.0
    request: dict[str, Any] | None = None
    response: dict[str, Any] | None = None
    details: list[dict[str, Any]] = field(default_factory=list)

    @property
    def status(self) -> Status:
        return worst_status(check.status for check in self.checks)

    def to_dict(self) -> dict[str, Any]:
        payload = {
            "name": self.name,
            "status": self.status,
            "duration_ms": round(self.duration_ms, 1),
            "request": self.request,
            "response": self.response,
            "checks": [check.to_dict() for check in self.checks],
        }
        if self.details:
            payload["details"] = self.details
        return payload


@dataclass
class ComponentResult:
    component: str
    scenarios: list[ScenarioResult]

    @property
    def status(self) -> Status:
        return worst_status(scenario.status for scenario in self.scenarios)

    def to_dict(self) -> dict[str, Any]:
        return {
            "component": self.component,
            "status": self.status,
            "scenarios": [scenario.to_dict() for scenario in self.scenarios],
        }


@dataclass
class RunReport:
    client: str
    env: str
    generated_at: str
    token_expires_at: str | None
    discovery: dict[str, Any]
    components: list[ComponentResult]
    cross_checks: list[CheckResult] = field(default_factory=list)

    @property
    def status(self) -> Status:
        return worst_status(
            chain(
                (component.status for component in self.components),
                (check.status for check in self.cross_checks),
            )
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "client": self.client,
            "env": self.env,
            "generated_at": self.generated_at,
            "token_expires_at": self.token_expires_at,
            "status": self.status,
            "discovery": self.discovery,
            "components": [component.to_dict() for component in self.components],
            "cross_checks": [check.to_dict() for check in self.cross_checks],
        }

    def save(self, directory: Path, filename: str | None = None) -> Path:
        directory.mkdir(parents=True, exist_ok=True)
        if filename is None:
            stamp = datetime.now(tz=UTC).strftime("%Y%m%dT%H%M%SZ")
            filename = f"run_{stamp}.json"
        path = directory / filename
        path.write_text(json.dumps(self.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8")
        return path

    def format(self) -> str:
        labels = STATUS_LABELS
        lines = [
            "CortexEye API Validation",
            f"client={self.client} env={self.env} generated={self.generated_at}",
        ]
        if self.token_expires_at:
            lines.append(f"token_expires_at={self.token_expires_at}")
        if self.discovery:
            lines.append(f"discovery={json.dumps(self.discovery, ensure_ascii=False)}")
        lines.append("")
        for component in self.components:
            lines.append(f"=== {component.component} [{labels[component.status]}] ===")
            for scenario in component.scenarios:
                lines.append(
                    f"[{labels[scenario.status]}] {component.component}.{scenario.name} "
                    f"({scenario.duration_ms:.0f} ms)"
                )
                for check in scenario.checks:
                    detail = f": {check.detail}" if check.detail else ""
                    lines.append(f"  {labels[check.status]} {check.name}{detail}")
                if scenario.details:
                    counts = Counter(row.get("status", "pass") for row in scenario.details)
                    lines.append(
                        f"  details: {len(scenario.details)} rows "
                        f"(pass={counts.get('pass', 0)} warn={counts.get('warn', 0)} "
                        f"fail={counts.get('fail', 0)})"
                    )
                lines.append("")
        if self.cross_checks:
            lines.append("=== cross-component checks ===")
            for check in self.cross_checks:
                detail = f": {check.detail}" if check.detail else ""
                lines.append(f"  {labels[check.status]} {check.name}{detail}")
            lines.append("")
        lines.append(f"RESULT: {labels[self.status]}")
        return "\n".join(lines)
