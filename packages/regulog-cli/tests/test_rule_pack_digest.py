"""Rule-pack digest persistence and replay drift reporting (issue #7)."""

import json
import re

from regulog_cli.main import app
from regulog_core import content_hash_rule_pack

DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")


def _persist(runner, tmp_path, rules_file):
    proof_path = tmp_path / "proof.json"
    result = runner.invoke(
        app,
        [
            "verify",
            "--json",
            "--rules-file",
            str(rules_file),
            "--persist",
            str(proof_path),
        ],
    )
    assert result.exit_code == 0, result.output
    return proof_path, json.loads(proof_path.read_text())


def test_persisted_record_stores_content_hash_not_path(runner, tmp_path, rules_file):
    _, record = _persist(runner, tmp_path, rules_file)
    digest = record["rule_pack_digests"]["resolved"]
    regulations = json.loads(rules_file.read_text())["regulations"]
    assert DIGEST_RE.match(digest)
    assert digest == content_hash_rule_pack(regulations=regulations, rules=None)
    assert digest != str(rules_file)


def test_replay_reports_no_drift_for_same_rules(runner, tmp_path, rules_file):
    proof_path, _ = _persist(runner, tmp_path, rules_file)
    result = runner.invoke(
        app, ["replay", str(proof_path), "--rules-file", str(rules_file), "--json"]
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["rule_pack_digest_drift"] is False
    assert payload["stored_rule_pack_digest"] == payload["current_rule_pack_digest"]


def test_replay_reports_drift_when_rules_change(runner, tmp_path, rules_file):
    proof_path, _ = _persist(runner, tmp_path, rules_file)
    changed = json.loads(rules_file.read_text())
    first = changed["regulations"][0]
    first["description"] = f"{first.get('description', '')} (revised)"
    changed_file = tmp_path / "rules-changed.json"
    changed_file.write_text(json.dumps(changed))
    result = runner.invoke(
        app, ["replay", str(proof_path), "--rules-file", str(changed_file), "--json"]
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["rule_pack_digest_drift"] is True
    assert payload["stored_rule_pack_digest"] != payload["current_rule_pack_digest"]
