"""Rule-pack digest persistence and replay drift reporting (issue #7)."""

from __future__ import annotations

import json
import re
from pathlib import Path

from typer.testing import CliRunner

from regulog_cli.app import app
from regulog_core import content_hash_rule_pack

DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")


def _persist(runner, tmp_path, sample_regulations):
    rules_file = tmp_path / "regs.json"
    rules_file.write_text(json.dumps(sample_regulations))
    persist_dir = tmp_path / "proofs"
    result = runner.invoke(
        app,
        [
            "verify",
            "--client",
            json.dumps({"knowledge_score": 5, "is_retail": False}),
            "--scenario",
            "Diversified equity fund recommendation",
            "--rules-file",
            str(rules_file),
            "--json",
            "--persist",
            str(persist_dir),
        ],
    )
    assert result.exit_code == 0, result.stdout + (result.stderr or "")
    proofs = list(persist_dir.glob("*.json"))
    assert len(proofs) == 1
    return rules_file, proofs[0], json.loads(proofs[0].read_text())


def test_persisted_record_stores_content_hash_not_path(
    runner: CliRunner, tmp_path: Path, sample_regulations: list[dict]
) -> None:
    rules_file, _, record = _persist(runner, tmp_path, sample_regulations)
    digest = record["rule_pack_digests"]["resolved"]
    assert DIGEST_RE.match(digest)
    assert digest == content_hash_rule_pack(
        regulations=sample_regulations, rules=None
    )
    assert digest != str(rules_file)


def test_replay_reports_no_drift_for_same_rules(
    runner: CliRunner, tmp_path: Path, sample_regulations: list[dict]
) -> None:
    rules_file, proof_path, _ = _persist(runner, tmp_path, sample_regulations)
    result = runner.invoke(
        app,
        ["replay", str(proof_path), "--rules-file", str(rules_file), "--json"],
    )
    assert result.exit_code == 0, result.stdout + (result.stderr or "")
    payload = json.loads(result.stdout)
    assert payload["rule_pack_digest_drift"] is False
    assert payload["stored_rule_pack_digest"] == payload["current_rule_pack_digest"]


def test_replay_reports_drift_when_rules_change(
    runner: CliRunner, tmp_path: Path, sample_regulations: list[dict]
) -> None:
    _, proof_path, _ = _persist(runner, tmp_path, sample_regulations)
    changed = json.loads(json.dumps(sample_regulations))
    changed[0]["description"] = f"{changed[0].get('description', '')} (revised)"
    changed_file = tmp_path / "regs-changed.json"
    changed_file.write_text(json.dumps(changed))
    result = runner.invoke(
        app,
        ["replay", str(proof_path), "--rules-file", str(changed_file), "--json"],
    )
    assert result.exit_code == 0, result.stdout + (result.stderr or "")
    payload = json.loads(result.stdout)
    assert payload["rule_pack_digest_drift"] is True
    assert payload["stored_rule_pack_digest"] != payload["current_rule_pack_digest"]
