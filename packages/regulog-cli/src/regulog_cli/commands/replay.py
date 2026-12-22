"""``regulog replay`` — re-run a stored proof and report whether it reproduces."""

from __future__ import annotations

import asyncio
import json
from dataclasses import asdict
from pathlib import Path
from typing import Any, Dict, List, Optional

import typer
from rich.table import Table

from regulog_cli.shared import (
    EXIT_INVALID_INPUT,
    EXIT_NON_COMPLIANT,
    exit_with,
    print_json,
    print_rich,
)


def _resolve_regulations(
    rules_pack: Optional[str],
    rules_file: Optional[Path],
    fallback: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    if rules_pack and rules_file:
        raise ValueError("supply --rules-pack OR --rules-file, not both")
    if rules_file is not None:
        data = json.loads(rules_file.read_text())
        if isinstance(data, dict) and "regulations" in data:
            return list(data["regulations"])
        if isinstance(data, list):
            return list(data)
        raise ValueError("rules file must be a JSON list or dict with 'regulations' key")
    if rules_pack:
        from regulog_core import get_rule_pack

        pack = get_rule_pack(rules_pack)
        if isinstance(pack, dict) and "regulations" in pack:
            return list(pack["regulations"])
        if hasattr(pack, "regulations"):
            return list(pack.regulations)
        raise ValueError(f"rule pack {rules_pack!r} has no regulations")
    return fallback


def replay(
    ctx: typer.Context,
    proof_path: Path = typer.Argument(..., exists=True, readable=True),
    rules_file: Optional[Path] = typer.Option(None, "--rules-file"),
    rules_pack: Optional[str] = typer.Option(None, "--rules-pack"),
    json_flag: bool = typer.Option(False, "--json"),
) -> None:
    """Read a proof record, re-run, and assert the verdict matches."""
    settings = ctx.obj.get("settings") if ctx.obj else None
    json_output = json_flag or bool(settings and settings.json_output)

    from regulog_core import (
        ClientProfile,
        ComplianceVerifier,
        content_hash_rule_pack,
        read_proof,
    )

    try:
        record = read_proof(proof_path)
    except (json.JSONDecodeError, OSError) as exc:
        exit_with(EXIT_INVALID_INPUT, f"[red]error[/red]: cannot read proof: {exc}")

    inputs = record.get("inputs", {}) if isinstance(record, dict) else {}
    original = record.get("verdict", {}) if isinstance(record, dict) else {}

    from regulog_core import samples

    if inputs.get("kind") == samples.RECORD_KIND:
        _replay_sample(record, json_output)
        return
    if inputs.get("kind") == CARVEOUT_RECORD_KIND:
        _replay_carveout(record, json_output)
        return

    client_payload = inputs.get("client") or {}
    if isinstance(client_payload, dict):
        client_profile = ClientProfile(**client_payload)
    else:
        client_profile = ClientProfile()

    scenario = inputs.get("scenario") or ""
    domain = inputs.get("domain") or "financial_services"
    fallback_regs = inputs.get("regulations") or []

    try:
        regulations = _resolve_regulations(rules_pack, rules_file, fallback_regs)
    except (ValueError, KeyError, json.JSONDecodeError, OSError) as exc:
        exit_with(EXIT_INVALID_INPUT, f"[red]error[/red]: {exc}")

    verifier = ComplianceVerifier()

    async def _run() -> Any:
        return await verifier.verify(
            scenario=scenario,
            client_profile=client_profile,
            domain=domain,
            regulations=regulations,
        )

    result = asyncio.run(_run())
    try:
        result_dict = asdict(result)
    except TypeError:
        result_dict = dict(result)

    stored_digests = record.get("rule_pack_digests") or {}
    stored_digest = stored_digests.get("resolved")
    current_digest = content_hash_rule_pack(regulations=regulations, rules=None)
    stored_is_digest = (
        isinstance(stored_digest, str)
        and len(stored_digest) == 64
        and all(c in "0123456789abcdef" for c in stored_digest)
    )
    digest_drift = stored_is_digest and stored_digest != current_digest
    matches = bool(original.get("compliant")) == bool(result_dict.get("compliant"))
    diff: Dict[str, Any] = {}
    for key in ("compliant", "regulations_cited", "violations"):
        if original.get(key) != result_dict.get(key):
            diff[key] = {"original": original.get(key), "replay": result_dict.get(key)}

    payload = {
        "proof_id": record.get("proof_id"),
        "matches": matches,
        "original_verdict_compliant": original.get("compliant"),
        "replay_verdict_compliant": result_dict.get("compliant"),
        "diff": diff,
        "rule_pack_digest_drift": digest_drift,
        "stored_rule_pack_digest": stored_digest,
        "current_rule_pack_digest": current_digest,
    }

    if json_output:
        print_json(payload)
    else:
        table = Table(title="regulog replay", show_header=True, header_style="bold")
        table.add_column("field")
        table.add_column("value")
        for k in (
            "proof_id",
            "matches",
            "original_verdict_compliant",
            "replay_verdict_compliant",
            "rule_pack_digest_drift",
        ):
            table.add_row(str(k), str(payload[k]))
        print_rich(table)
        if diff:
            dt = Table(title="diff", show_header=True, header_style="bold yellow")
            dt.add_column("field")
            dt.add_column("original")
            dt.add_column("replay")
            for k, v in diff.items():
                dt.add_row(k, str(v["original"]), str(v["replay"]))
            print_rich(dt)

    if not matches:
        raise typer.Exit(EXIT_NON_COMPLIANT)


#: ``inputs.kind`` of a proof record written with a carveout pack (regulog-carveout).
CARVEOUT_RECORD_KIND = "regulog.carveout/v1"


def _replay_carveout(record: Dict[str, Any], json_output: bool) -> None:
    """Re-run carveout on a stored record; it must reproduce the same decision_id."""
    from regulog_cli.shared import EXIT_CAPABILITY_MISSING

    try:
        from regulog_carveout import CarveoutUnavailable, replay as carveout_replay
    except ImportError:
        exit_with(EXIT_CAPABILITY_MISSING,
                  "[red]error[/red]: this proof was made with a carveout pack; install the "
                  "carveout backend (`uv sync --all-packages --all-extras`)")
    try:
        report = carveout_replay(record)
    except CarveoutUnavailable as exc:
        exit_with(EXIT_CAPABILITY_MISSING, f"[red]error[/red]: {exc}")
    except (KeyError, ValueError, TypeError) as exc:
        exit_with(EXIT_INVALID_INPUT, f"[red]error[/red]: cannot replay: {exc}")
    payload = {
        "proof_id": report["proof_id"],
        "matches": report["reproduced"],
        "decision_id_matches": report["decision_id_matches"],
        "record_intact": report["record_intact"],
        "digests_match": report["digests_match"],
        "facts_match": report["facts_match"],
        "original_verdict": report["stored"]["verdict"],
        "replay_verdict": report["replayed"]["verdict"],
        "original_decision_id": report["stored"]["decision_id"],
        "replay_decision_id": report["replayed"]["decision_id"],
        "differences": report["differences"],
    }
    if json_output:
        print_json(payload)
    else:
        table = Table(title="regulog replay (carveout)", show_header=True, header_style="bold")
        table.add_column("field")
        table.add_column("value")
        for k, v in payload.items():
            table.add_row(k, str(v))
        print_rich(table)
    if not payload["matches"]:
        raise typer.Exit(EXIT_NON_COMPLIANT)


def _replay_sample(record: Dict[str, Any], json_output: bool) -> None:
    """Replay a record written by ``regulog demo``, ``verify --sample`` or the UI."""
    from regulog_core import samples

    try:
        report = samples.replay(record)
    except (KeyError, ValueError, TypeError) as exc:
        exit_with(EXIT_INVALID_INPUT, f"[red]error[/red]: cannot replay: {exc}")
    payload = {
        "proof_id": report["proof_id"],
        "matches": report["reproduced"],
        "digests_match": report["digests_match"],
        "verdict_matches": report["verdict_matches"],
        "original_verdict": report["stored"].get("verdict"),
        "replay_verdict": report["recomputed"].get("verdict"),
        "diff": {k: {"original": report["stored"].get(k), "replay": report["recomputed"].get(k)}
                 for k in report["differences"]},
    }
    if json_output:
        print_json(payload)
    else:
        table = Table(title="regulog replay", show_header=True, header_style="bold")
        table.add_column("field")
        table.add_column("value")
        for k in ("proof_id", "matches", "digests_match", "original_verdict", "replay_verdict"):
            table.add_row(k, str(payload[k]))
        print_rich(table)
    if not payload["matches"]:
        raise typer.Exit(EXIT_NON_COMPLIANT)


__all__ = ["replay"]
