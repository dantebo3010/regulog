"""``regulog verify`` — run a one-shot compliance verification.

Reads a client profile + scenario, resolves regulations from a rule-pack
(via the ``regulog.rule_packs`` entry-point group) or from a JSON file,
constructs a :class:`regulog_core.ComplianceVerifier`, runs ``verify()`` and
emits the verdict either as a Rich table or as JSON.

A backend pack (``--rules-pack carveout:<pack-id>``) brings its own verifier:
it is built with ``--facts``, ``--require-approved/--no-require-approved``,
``--certify`` and ``--llm-facts`` and used instead of ``ComplianceVerifier``.

Exit-code policy: ``0`` compliant, ``1`` non-compliant, ``2`` invalid input,
``3`` a selected backend is not installed.
"""

from __future__ import annotations

import asyncio
import json
import sys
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


def _load_json_arg(value: Optional[str]) -> Optional[Any]:
    """Parse a value that can be ``None``, ``-`` (stdin), ``@/path``, or
    a JSON literal. Raises :class:`ValueError` on parse failure."""
    if value is None:
        return None
    if value == "-":
        raw = sys.stdin.read()
    elif value.startswith("@"):
        path = Path(value[1:])
        raw = path.read_text()
    else:
        raw = value
    return json.loads(raw)


def _coerce_client(value: Any) -> Any:
    from regulog_core import ClientProfile

    if value is None:
        return ClientProfile()
    if isinstance(value, dict):
        return ClientProfile(**value)
    raise ValueError("client profile must be a JSON object")


def _load_pack(rules_pack: str) -> Any:
    from regulog_core import get_rule_pack

    return get_rule_pack(rules_pack)


def _pack_regulations(rules_pack: str, pack: Any) -> List[Dict[str, Any]]:
    if isinstance(pack, dict) and "regulations" in pack:
        return list(pack["regulations"])
    if hasattr(pack, "regulations"):
        return list(pack.regulations)
    raise ValueError(
        f"rule pack {rules_pack!r} did not expose a 'regulations' attribute or key"
    )


def _resolve_regulations(
    rules_pack: Optional[str],
    rules_file: Optional[Path],
) -> List[Dict[str, Any]]:
    if rules_pack and rules_file:
        raise ValueError("supply --rules-pack OR --rules-file, not both")
    if rules_file is not None:
        if not rules_file.exists():
            raise ValueError(f"rules file not found: {rules_file}")
        data = json.loads(rules_file.read_text())
        if isinstance(data, dict) and "regulations" in data:
            return list(data["regulations"])
        if isinstance(data, list):
            return list(data)
        raise ValueError("rules file must be a JSON list or dict with 'regulations' key")
    if rules_pack:
        return _pack_regulations(rules_pack, _load_pack(rules_pack))
    return []


def _result_to_dict(result: Any) -> Dict[str, Any]:
    if hasattr(result, "to_dict"):
        return result.to_dict()
    try:
        return asdict(result)
    except TypeError:
        # Already a plain dict-like object.
        return dict(result)


def verify(
    ctx: typer.Context,
    client: Optional[str] = typer.Option(
        None,
        "--client",
        help="Client profile JSON: literal, @path, or - for stdin.",
    ),
    promotion: Optional[str] = typer.Option(
        None,
        "--promotion",
        help="Promotion JSON: literal, @path, or - for stdin (optional).",
    ),
    scenario: Optional[str] = typer.Option(
        None,
        "--scenario",
        help="Free-text scenario describing the recommendation under review.",
    ),
    rules_pack: Optional[str] = typer.Option(
        None,
        "--rules-pack",
        help="Identifier of an installed rule pack (entry-point regulog.rule_packs).",
    ),
    rules_file: Optional[Path] = typer.Option(
        None,
        "--rules-file",
        help="Path to a JSON file with a list of regulations.",
    ),
    sample: Optional[str] = typer.Option(
        None,
        "--sample",
        help="Check against a bundled sample pack: crypto-promotions | suitability | "
             "fca-conduct (illustrative paraphrases, see `regulog samples`).",
    ),
    example: Optional[str] = typer.Option(
        None,
        "--example",
        help="Run a ready-made scenario by id (see `regulog samples`).",
    ),
    top_k: int = typer.Option(5, "--top-k", help="Top-K hint when a search tool is wired."),
    domain: str = typer.Option("financial_services", "--domain"),
    json_flag: bool = typer.Option(False, "--json", help="Emit JSON instead of a table."),
    persist: Optional[Path] = typer.Option(
        None,
        "--persist",
        help="Directory to write a proof record JSON via regulog_core.write_proof.",
    ),
    facts: Optional[str] = typer.Option(
        None,
        "--facts",
        help="Structured facts for a fact-based backend (carveout:<pack-id>): JSON literal, "
             "@path or - for stdin. The most reliable route; recorded as supplied.",
    ),
    require_approved: bool = typer.Option(
        True,
        "--require-approved/--no-require-approved",
        help="carveout packs: count only approved rules (default; today's draft packs then "
             "escalate). --no-require-approved shows what the draft rules say.",
    ),
    certify: bool = typer.Option(
        False, "--certify",
        help="carveout packs: also check the decision in Lean 4 (needs Lean) and record the "
             "certificate hash.",
    ),
    llm_facts: bool = typer.Option(
        False, "--llm-facts",
        help="carveout packs: also draft facts with an LLM (needs OPENAI_API_KEY); labelled "
             "unverified in the record.",
    ),
) -> None:
    """Run the verifier and exit with the policy code."""
    settings = ctx.obj.get("settings") if ctx.obj else None
    json_output = json_flag or bool(settings and settings.json_output)

    try:
        client_payload = _load_json_arg(client)
        promotion_payload = _load_json_arg(promotion)
        facts_payload = _load_json_arg(facts)
        client_profile = _coerce_client(client_payload)
        if facts_payload is not None and not isinstance(facts_payload, dict):
            raise ValueError("--facts must be a JSON object")
    except (json.JSONDecodeError, ValueError, TypeError, OSError) as exc:
        exit_with(EXIT_INVALID_INPUT, f"[red]error[/red]: {exc}")

    if sample or example:
        if rules_pack or rules_file:
            exit_with(EXIT_INVALID_INPUT,
                      "[red]error[/red]: --sample/--example cannot be combined with rules")
        _verify_sample(sample, example, scenario, client_payload, json_output, persist)
        return

    if not scenario:
        if isinstance(promotion_payload, dict):
            scenario = (
                promotion_payload.get("scenario")
                or promotion_payload.get("text")
                or json.dumps(promotion_payload)
            )
        else:
            scenario = ""

    from regulog_core import RulePackUnavailable

    pack: Any = None
    try:
        if rules_pack and not rules_file:
            pack = _load_pack(rules_pack)
            regulations = _pack_regulations(rules_pack, pack)
        else:
            regulations = _resolve_regulations(rules_pack, rules_file)
    except RulePackUnavailable as exc:
        from regulog_cli.shared import EXIT_CAPABILITY_MISSING

        exit_with(EXIT_CAPABILITY_MISSING, f"[red]error[/red]: {exc}")
    except (ValueError, KeyError, json.JSONDecodeError, OSError) as exc:
        exit_with(EXIT_INVALID_INPUT, f"[red]error[/red]: {exc}")

    from regulog_core import (
            ComplianceVerifier,
            content_hash_rule_pack,
            make_proof_record,
            write_proof,
        )

    backend = pack if isinstance(pack, dict) and pack.get("verifier_factory") else None
    if backend is None and (facts_payload is not None or certify or llm_facts
                            or not require_approved):
        exit_with(EXIT_INVALID_INPUT,
                  "[red]error[/red]: --facts, --certify, --llm-facts and "
                  "--no-require-approved need a fact-based rule pack such as "
                  "--rules-pack carveout:<pack-id>")

    verifier: Any
    if backend is not None:
        options: Dict[str, Any] = {"require_approved": require_approved, "certify": certify}
        if llm_facts:
            from regulog_carveout.extractors import default_extractors
            from regulog_carveout.llm import LLMFactExtractor

            pack_id = str(backend["id"]).split(":", 1)[-1]
            options["extractors"] = default_extractors(pack_id) + [LLMFactExtractor()]
        verifier = backend["verifier_factory"](**options)
    else:
        verifier = ComplianceVerifier()

    async def _run() -> Any:
        kwargs: Dict[str, Any] = {}
        if backend is not None and facts_payload is not None:
            kwargs["facts"] = facts_payload
        return await verifier.verify(
            scenario=scenario or "",
            client_profile=client_profile,
            domain=domain,
            top_k=top_k,
            regulations=None if backend is not None else regulations,
            **kwargs,
        )

    result = asyncio.run(_run())
    result_dict = _result_to_dict(result)

    if persist is not None:
        if backend is not None and backend.get("make_record"):
            record = backend["make_record"](result)
        else:
            record = make_proof_record(
                inputs={
                    "client": client_payload,
                    "scenario": scenario,
                    "promotion": promotion_payload,
                    "regulations": regulations,
                    "domain": domain,
                },
                verdict=result_dict,
                rule_pack_digests={
                    "resolved": content_hash_rule_pack(regulations=regulations, rules=None)},
                regulog_version="0.3.0",
            )
        path = write_proof(record, persist)
        if not json_output:
            print_rich(f"[dim]proof record -> {path}[/]")

    if json_output:
        print_json(result_dict)
    else:
        _render_result(result_dict)

    if not result_dict.get("compliant", False):
        raise typer.Exit(EXIT_NON_COMPLIANT)


def _verify_sample(
    pack_id: Optional[str],
    example: Optional[str],
    text: Optional[str],
    client_payload: Any,
    json_output: bool,
    persist: Optional[Path],
) -> None:
    from regulog_core import samples, write_proof
    from regulog_core.samples.tour import MissingCapability, run_request

    try:
        sc = samples.get_scenario(example) if example else None
        pack_id = pack_id or (sc.pack_id if sc else None)
        text = text if text is not None else (sc.text if sc else None)
        if not text:
            raise ValueError("--scenario TEXT is required with --sample")
        profile = client_payload if client_payload is not None else (
            sc.client_profile if sc else {})
        if not isinstance(profile, dict):
            raise ValueError("client profile must be a JSON object")
        out = run_request(
            str(pack_id), text, profile,
            stale_audit=bool(sc and sc.stale_audit),
            retrieval=sc.retrieval if sc else "all",
            top_k=sc.top_k if sc else 5,
            scenario=sc,
        )
    except KeyError as exc:
        exit_with(EXIT_INVALID_INPUT, f"[red]error[/red]: {exc.args[0]}")
    except (ValueError, TypeError) as exc:
        exit_with(EXIT_INVALID_INPUT, f"[red]error[/red]: {exc}")
    except MissingCapability as exc:
        from regulog_cli.shared import EXIT_CAPABILITY_MISSING

        exit_with(EXIT_CAPABILITY_MISSING, f"[red]error[/red]: {exc}")

    result = out["result"]
    if persist is not None:
        write_proof(out["record"], persist)
    if json_output:
        print_json(result)
    else:
        _render_result(result)
        print_rich(f"[dim]{samples.DISCLAIMER}[/]")
    if not result.get("compliant", False):
        raise typer.Exit(EXIT_NON_COMPLIANT)


def _render_result(result: Dict[str, Any]) -> None:
    table = Table(title="regulog verify", show_header=True, header_style="bold")
    table.add_column("field")
    table.add_column("value")

    compliant = result.get("compliant", False)
    escalation = result.get("escalation_required", False)
    consistent = result.get("engines_consistent")
    table.add_row("verdict", str(result.get("verdict", "")))
    table.add_row("compliant", "yes" if compliant else "no")
    table.add_row("escalation_required", "yes" if escalation else "no")
    for reason in result.get("escalation_reasons") or []:
        table.add_row("escalation_reason", reason)
    table.add_row("proof_id", str(result.get("proof_id", "")))
    table.add_row("regulations_cited", ", ".join(result.get("regulations_cited", []) or []) or "-")
    table.add_row(
        "regulations_considered",
        str(len(result.get("regulations_considered", []) or [])),
    )
    table.add_row("violations", str(len(result.get("violations", []) or [])))
    table.add_row("engines_run", ", ".join(result.get("engines_run", []) or []))
    table.add_row(
        "engines_consistent",
        "n/a (one engine)" if consistent is None else ("yes" if consistent else "NO"),
    )
    table.add_row("principle_assessments", str(len(result.get("principle_assessments", []) or [])))
    table.add_row("verification_time_ms", str(result.get("verification_time_ms", 0)))
    print_rich(table)

    violations = result.get("violations") or []
    if violations:
        vt = Table(title="violations", show_header=True, header_style="bold red")
        vt.add_column("#")
        vt.add_column("predicate")
        vt.add_column("args")
        vt.add_column("regulation")
        for i, v in enumerate(violations, start=1):
            if isinstance(v, dict):
                vt.add_row(
                    str(i),
                    str(v.get("predicate", "")),
                    str(v.get("args", v)),
                    ", ".join(v.get("regulation_ids") or []),
                )
            else:
                vt.add_row(str(i), "(opaque)", str(v), "")
        print_rich(vt)

    if result.get("carveout"):
        _render_carveout(result["carveout"])

    assessments = result.get("principle_assessments") or []
    if assessments:
        at = Table(title="principle assessments", show_header=True, header_style="bold yellow")
        at.add_column("principle")
        at.add_column("confidence")
        at.add_column("escalation")
        at.add_column("clusters")
        for a in assessments:
            clusters = ""
            ca_list = a.get("cluster_assessments") or []
            if ca_list:
                clusters = ", ".join(
                    f"{c.get('name', '')}={c.get('confidence_score', 0):.2f}"
                    for c in ca_list
                )
            at.add_row(
                str(a.get("principle_id", "")),
                f"{a.get('confidence_score', 0):.2f}",
                "yes" if a.get("escalation_required") else "no",
                clusters,
            )
        print_rich(at)


def _render_carveout(block: Dict[str, Any]) -> None:
    """The carveout evidence: decision id, facts and the verbatim provisions cited."""
    from rich.panel import Panel

    if block.get("error"):
        print_rich(f"[yellow]carveout could not decide:[/] {block['error']}")
        return
    counts = (block.get("facts") or {}).get("counts") or {}
    print_rich(
        f"[bold]backed by carveout[/] {block.get('carveout_version')}: pack "
        f"{block.get('pack')} v{block.get('pack_version')}, carveout verdict "
        f"[bold]{block.get('verdict')}[/], require_approved="
        f"{str(block.get('require_approved')).lower()}\n"
        f"decision_id {block.get('decision_id')}\n"
        f"pack_digest {block.get('pack_digest')}\n"
        f"facts: {counts.get('supplied', 0)} supplied, {counts.get('extracted', 0)} extracted, "
        f"{counts.get('conflicts', 0)} conflicting, {counts.get('unknown', 0)} unknown")
    extracted = (block.get("facts") or {}).get("extracted") or {}
    if extracted:
        et = Table(title="facts extracted (route b)", show_header=True, header_style="bold")
        et.add_column("fact")
        et.add_column("value")
        et.add_column("evidence")
        for name, e in extracted.items():
            et.add_row(name, json.dumps(e["value"]), f"{e['evidence']} [{e['extractor']}]")
        print_rich(et)
    shown = set()
    for f in block.get("findings") or []:
        for p in f.get("provisions") or []:
            if not p.get("text") or p["provision_id"] in shown or len(shown) >= 3:
                continue
            shown.add(p["provision_id"])
            print_rich(Panel(
                f"{p['text']}\n[dim]sha256 {p.get('sha256')} "
                f"({'verified' if p.get('sha256_verified') else 'NOT verified'}) · "
                f"{p.get('source_url') or p.get('source')} · {p.get('licence')}[/]",
                title=f"[bold]{p['provision_id']}[/] (verbatim, cited by {f['rule']})",
                expand=False))
    print_rich(f"[dim]{block.get('caveat')}[/]")


__all__ = ["verify"]
