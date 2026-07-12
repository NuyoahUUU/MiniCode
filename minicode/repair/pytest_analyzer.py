from __future__ import annotations

import re

from pydantic import BaseModel


class FailureReport(BaseModel):
    test_name: str
    file_path: str | None = None
    line_number: int | None = None
    error_type: str | None = None
    assertion_summary: str = ""


class PytestFailureAnalyzer:
    """Parse small, deterministic pytest failure reports.

    This is intentionally conservative. It extracts enough structure for the
    next repair-planning step without trying to be a full pytest parser.
    """

    _HEADER_RE = re.compile(r"^_+\s+(?P<test_name>.*?)\s+_+$")
    _LOCATION_RE = re.compile(
        r"^(?P<file_path>\S+\.py):(?P<line_number>\d+):\s*(?P<error_type>\w+)"
    )

    def analyze(self, output: str) -> list[FailureReport]:
        lines = output.splitlines()
        header_indexes = [
            index
            for index, line in enumerate(lines)
            if self._HEADER_RE.match(line.strip())
        ]
        reports: list[FailureReport] = []
        for offset, start in enumerate(header_indexes):
            end = (
                header_indexes[offset + 1]
                if offset + 1 < len(header_indexes)
                else len(lines)
            )
            section = lines[start:end]
            report = self._analyze_section(section)
            if report:
                reports.append(report)
        return reports

    def _analyze_section(self, section: list[str]) -> FailureReport | None:
        if not section:
            return None
        header = self._HEADER_RE.match(section[0].strip())
        if not header:
            return None

        location = self._find_location(section)
        return FailureReport(
            test_name=header.group("test_name").strip(),
            file_path=location.get("file_path"),
            line_number=location.get("line_number"),
            error_type=location.get("error_type"),
            assertion_summary=self._find_assertion_summary(section),
        )

    def _find_location(self, section: list[str]) -> dict[str, object]:
        for line in section:
            match = self._LOCATION_RE.match(line.strip())
            if not match:
                continue
            return {
                "file_path": self._normalize_test_path(match.group("file_path")),
                "line_number": int(match.group("line_number")),
                "error_type": match.group("error_type"),
            }
        return {}

    @staticmethod
    def _normalize_test_path(file_path: str) -> str:
        normalized = file_path.replace("\\", "/")
        tests_marker = "/tests/"
        if normalized.startswith("/") and tests_marker in normalized:
            return "tests/" + normalized.split(tests_marker, 1)[1]
        return normalized

    @staticmethod
    def _find_assertion_summary(section: list[str]) -> str:
        fallback = ""
        for line in section:
            stripped = line.strip()
            if not stripped.startswith("E"):
                continue
            summary = stripped.removeprefix("E").strip()
            if summary.startswith("assert "):
                return summary
            if not fallback:
                fallback = summary
        return fallback
