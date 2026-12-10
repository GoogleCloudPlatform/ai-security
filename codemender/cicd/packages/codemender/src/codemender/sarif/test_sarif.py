# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

# Governing: docs/openspec/specs/tech/components/find-diff/spec.md#req-0005
# Governing: docs/openspec/specs/tech/components/fix/spec.md#req-0002
# Governing: docs/openspec/specs/tech/components/verify/spec.md#req-0002
# Governing: docs/openspec/specs/tech/components/verify/spec.md#req-0005
# Governing: docs/openspec/specs/tech/systems/codemender-runner/spec.md#req-0003
"""Unit tests for `codemender.sarif`."""

import hashlib
import json
from typing import Any, Dict
import unittest

from codemender import sarif
from codemender.cm import Finding


def _cm_sarif() -> Dict[str, Any]:
  """Returns a SARIF log shaped like `cm report --format sarif` output.

  Like cm, every result has a `security-severity` property and no
  `fingerprints` or `partialFingerprints`. Two results share `"7.5"`.
  """
  rules, results = [], []
  for severity, rule_id, uri, start_line, title in (
      ("9.0", "CWE-89", "routes/login.ts", 34, "SQL injection"),
      ("7.5", "CWE-79", "routes/search.ts", 10, "Reflected XSS"),
      ("7.5", "CWE-22", "routes/fileServer.ts", 52, "Path traversal"),
  ):
    rules.append({
        "id": rule_id,
        "shortDescription": {"text": rule_id},
        "properties": {"security-severity": severity},
    })
    results.append({
        "ruleId": rule_id,
        "level": "error",
        "message": {"text": title, "markdown": f"**{title}**"},
        "locations": [{
            "physicalLocation": {
                "artifactLocation": {"uri": uri},
                "region": {"startLine": start_line, "endLine": start_line + 2},
            }
        }],
        "properties": {"security-severity": severity},
    })
  driver = {"name": "CodeMender", "version": "dev", "rules": rules}
  return {
      "version": "2.1.0",
      "runs": [{"tool": {"driver": driver}, "results": results}],
  }


def _hash_id(path: str, rule_id: str, start_line: int, message: str) -> str:
  """Returns the 12-hex REQ-0009 hash of path, rule ID, start line, message."""
  key = f"{path}|{rule_id}|{start_line}|{message}"
  return hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]


class TestSarifDocument(unittest.TestCase):
  """Tests for `SarifDocument` parsing, inspection, and serialization."""

  def test_from_json_valid_sarif(self) -> None:
    payload = {
        "version": "2.1.0",
        "runs": [
            {
                "tool": {"driver": {"name": "cm"}},
                "results": [
                    {"ruleId": "CWE-787", "message": {"text": "oob write"}},
                ],
            }
        ],
    }
    doc = sarif.SarifDocument.from_json(json.dumps(payload, indent=2))
    self.assertEqual(doc.result_count, 1)
    self.assertEqual(len(doc.runs), 1)
    self.assertEqual(len(doc.results), 1)
    self.assertEqual(doc.results[0]["ruleId"], "CWE-787")

  def test_from_json_multiple_runs_and_empty_results(self) -> None:
    payload = {
        "version": "2.1.0",
        "runs": [
            {"results": [{"ruleId": "R1"}, {"ruleId": "R2"}]},
            {"results": []},
            {"tool": {"driver": {"name": "no-results-key"}}},
            "ignore-non-dict-run",
            {"results": [{"ruleId": "R3"}, "ignore-non-dict-result"]},
        ],
    }
    doc = sarif.SarifDocument.from_dict(payload)
    # `result_count` counts total entries in `results` lists (including non-dict
    # items if any), whereas `.results` filters to dict items.
    self.assertEqual(doc.result_count, 4)
    self.assertEqual([r["ruleId"] for r in doc.results], ["R1", "R2", "R3"])

  def test_from_json_invalid_json_raises_sarif_json_error(self) -> None:
    with self.assertRaises(sarif.SarifJsonError) as ctx:
      sarif.SarifDocument.from_json("{not valid json")
    self.assertIsInstance(ctx.exception, sarif.SarifError)

  def test_from_json_non_dict_or_missing_runs_raises_schema_error(self) -> None:
    for invalid in ["[]", '{"version": "2.1.0"}', '{"runs": "not-a-list"}']:
      with self.subTest(invalid=invalid):
        with self.assertRaises(sarif.SarifSchemaError) as ctx:
          sarif.SarifDocument.from_json(invalid)
        self.assertIsInstance(ctx.exception, sarif.SarifError)
        self.assertIn("runs", str(ctx.exception))

  def test_to_json_is_single_line_by_default(self) -> None:
    doc = sarif.SarifDocument.from_dict({"version": "2.1.0", "runs": []})
    serialized = doc.to_json()
    self.assertNotIn("\n", serialized)
    self.assertEqual(json.loads(serialized), {"version": "2.1.0", "runs": []})
    self.assertEqual(doc.active_result_count, 0)

  def test_active_result_count_excludes_dismissed_and_suppressed(self) -> None:
    doc = sarif.SarifDocument.from_dict({
        "version": "2.1.0",
        "runs": [{
            "results": [
                {"ruleId": "R1"},
                {"ruleId": "R2", "properties": {"status": "DISMISSED"}},
                {"ruleId": "R3", "suppressions": [{"kind": "inSource"}]},
                {"ruleId": "R4", "suppressions": []},
                {"ruleId": "R5", "properties": {"status": "FALSE_POSITIVE"}},
                "non-dict-ignored",
            ]
        }],
    })
    self.assertEqual(doc.active_result_count, 2)


# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0011
class TestFindingSeverity(unittest.TestCase):
  """Tests how `SarifDocument.to_findings()` decodes `Finding.severity`."""

  def _severity(self, result_props: Any, rule_props: Any = None) -> str:
    result: Dict[str, Any] = {
        "ruleId": "CWE-79",
        "level": "error",
        "message": {"text": "Reflected XSS"},
    }
    if result_props is not None:
      result["properties"] = result_props
    rule: Dict[str, Any] = {"id": "CWE-79"}
    if rule_props is not None:
      rule["properties"] = rule_props
    report = {
        "version": "2.1.0",
        "runs": [{
            "tool": {"driver": {"name": "CodeMender", "rules": [rule]}},
            "results": [result],
        }],
    }
    (finding,) = sarif.SarifDocument.from_dict(report).to_findings()
    return finding.severity

  def test_cm_scores_decode_to_cm_labels(self) -> None:
    for score, label in (
        ("9.0", "CRITICAL"),
        ("7.5", "HIGH"),
        ("5.0", "MEDIUM"),
        ("2.0", "LOW"),
    ):
      with self.subTest(score=score):
        self.assertEqual(self._severity({"security-severity": score}), label)

  def test_band_boundaries(self) -> None:
    for score, label in (
        ("10.0", "CRITICAL"),
        ("9.0", "CRITICAL"),
        ("8.9", "HIGH"),
        ("7.0", "HIGH"),
        ("6.9", "MEDIUM"),
        ("4.0", "MEDIUM"),
        ("3.9", "LOW"),
        ("0.1", "LOW"),
        (8, "HIGH"),
        (9.5, "CRITICAL"),
    ):
      with self.subTest(score=score):
        self.assertEqual(self._severity({"security-severity": score}), label)

  def test_missing_or_invalid_score_is_empty(self) -> None:
    for props in (
        None,
        {},
        {"security-severity": None},
        {"security-severity": ""},
        {"security-severity": "high"},
        {"security-severity": "0.0"},
        {"security-severity": 0},
        {"security-severity": "-1"},
        {"security-severity": "10.1"},
        {"security-severity": "11"},
        {"security-severity": "nan"},
        {"security-severity": "inf"},
        {"security-severity": True},
        {"security-severity": ["9.0"]},
        "not-a-dict",
    ):
      with self.subTest(props=props):
        self.assertEqual(self._severity(props), "")

  def test_rule_level_score_is_ignored(self) -> None:
    self.assertEqual(self._severity(None, {"security-severity": "9.0"}), "")
    self.assertEqual(
        self._severity(
            {"security-severity": "7.5"}, {"security-severity": "9.0"}
        ),
        "HIGH",
    )

  def test_level_does_not_drive_severity(self) -> None:
    findings = sarif.SarifDocument.from_dict(_cm_sarif()).to_findings()
    self.assertEqual(
        [(f.level, f.severity) for f in findings],
        [("error", "CRITICAL"), ("error", "HIGH"), ("error", "HIGH")],
    )


# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0003
# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0009
class TestFindingId(unittest.TestCase):
  """Tests how `SarifDocument.to_findings()` picks `Finding.finding_id`."""

  def test_cm_results_sharing_a_severity_get_distinct_hash_ids(self) -> None:
    text = json.dumps(_cm_sarif())
    findings = sarif.SarifDocument.from_json(text).to_findings()
    ids = [finding.finding_id for finding in findings]
    self.assertEqual(len(set(ids)), len(ids), ids)
    for finding_id in ids:
      self.assertNotIn(finding_id, ("9.0", "7.5", "5.0", "2.0"))
    self.assertEqual(
        ids,
        [
            _hash_id("routes/login.ts", "CWE-89", 34, "SQL injection"),
            _hash_id("routes/search.ts", "CWE-79", 10, "Reflected XSS"),
            _hash_id("routes/fileServer.ts", "CWE-22", 52, "Path traversal"),
        ],
    )
    findings_again = sarif.SarifDocument.from_json(text).to_findings()
    self.assertEqual([finding.finding_id for finding in findings_again], ids)

  def test_non_identifier_properties_are_ignored(self) -> None:
    report = _cm_sarif()
    report["runs"][0]["results"][1]["properties"] = {
        "status": "OPEN",
        "updated_at": "2026-10-30T00:00:00Z",
        "dismiss_reason": "not exploitable",
    }
    findings = sarif.SarifDocument.from_dict(report).to_findings()
    self.assertEqual(
        findings[1].finding_id,
        _hash_id("routes/search.ts", "CWE-79", 10, "Reflected XSS"),
    )

  def test_cm_finding_id_property_is_ignored(self) -> None:
    # cm's internal finding IDs change on every run (ADR-0004).
    report = _cm_sarif()
    report["runs"][0]["results"][0]["properties"] = {
        "finding_id": "9f7b066a-0d33-5ced-b834-9ad42e83aa40",
        "confidence": 100,
        "status": "OPEN",
    }
    findings = sarif.SarifDocument.from_dict(report).to_findings()
    self.assertEqual(
        findings[0].finding_id,
        _hash_id("routes/login.ts", "CWE-89", 34, "SQL injection"),
    )

  def test_fingerprints_win_over_partial_fingerprints(self) -> None:
    report = _cm_sarif()
    result = report["runs"][0]["results"][1]
    result["fingerprints"] = {"primary": "abc123"}
    result["partialFingerprints"] = {"primaryLocationLineHash": "def456"}
    findings = sarif.SarifDocument.from_dict(report).to_findings()
    self.assertEqual(findings[1].finding_id, "abc123")

  def test_partial_fingerprints_are_used_without_fingerprints(self) -> None:
    # `@codemender verify` stores the finding ID in `partialFingerprints`.
    report = _cm_sarif()
    report["runs"][0]["results"][1]["partialFingerprints"] = {
        "primaryLocationLineHash": "aabbcc112233"
    }
    findings = sarif.SarifDocument.from_dict(report).to_findings()
    self.assertEqual(findings[1].finding_id, "aabbcc112233")

  def test_from_finding_builds_round_trippable_sarif_document(self) -> None:
    doc = sarif.SarifDocument.from_finding(
        Finding(
            finding_id="fp-1234",
            rule_id="CWE-89",
            level="ERROR",
            message="SQL injection in query builder",
            file_path="./src/db/../db/query.py",
            start_line=12,
            end_line=15,
        )
    )
    self.assertEqual(doc.data["$schema"], sarif.SARIF_SCHEMA_URL)
    self.assertEqual(doc.data["version"], "2.1.0")
    self.assertEqual(doc.result_count, 1)
    findings = doc.to_findings()
    self.assertEqual(len(findings), 1)
    finding = findings[0]
    self.assertEqual(finding.finding_id, "fp-1234")
    self.assertEqual(finding.rule_id, "CWE-89")
    self.assertEqual(finding.level, "error")
    self.assertEqual(finding.message, "SQL injection in query builder")
    self.assertEqual(finding.file_path, "src/db/query.py")
    self.assertEqual(finding.start_line, 12)
    self.assertEqual(finding.end_line, 15)

  def test_from_finding_defaults_and_rejects_path_traversal(self) -> None:
    doc = sarif.SarifDocument.from_finding(
        Finding(
            finding_id="fp-empty",
            rule_id="",
            level="",
            message="",
            file_path="../../etc/passwd",
            start_line=0,
            end_line=0,
        )
    )
    result = doc.results[0]
    self.assertEqual(result["ruleId"], "unknown")
    self.assertEqual(result["level"], "warning")
    self.assertEqual(
        result["message"]["text"], "Vulnerability finding fp-empty"
    )
    phys = result["locations"][0]["physicalLocation"]
    self.assertEqual(phys["artifactLocation"]["uri"], "")
    self.assertEqual(phys["region"], {"startLine": 1, "endLine": 1})

    titled_doc = sarif.SarifDocument.from_finding(
        Finding(finding_id="fp-title", title="SQL Injection")
    )
    self.assertEqual(
        titled_doc.results[0]["message"]["text"], "SQL Injection"
    )


if __name__ == "__main__":
  unittest.main()
