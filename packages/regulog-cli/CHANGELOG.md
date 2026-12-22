# Changelog

All notable changes to `regulog-cli` are recorded here.

## [Unreleased]

### Fixed
- `regulog verify --persist` records the SHA-256 content hash of the resolved regulations in `rule_pack_digests` instead of the rules-file path or pack name, and `regulog replay` reports `rule_pack_digest_drift` when the rules have changed since the proof was recorded. (#7)
- `regulog process` reports unreadable PDFs as invalid input (exit 2) without writing an SRF. (#50)

## [0.3.0] - 2026-04-29

Initial extraction from the legacy monorepo CLI.

### Added
- Unified `regulog` console script built on Typer + Rich.
- Subcommands: `verify`, `process`, `quality`, `index`, `rules` (pack/sign/verify/show/list),
  `replay`, `scenarios` (list/run), `regimes` (list/info), `init`, `doctor`, `version`.
- Layered Pydantic-Settings configuration: CLI flags > env (`REGULOG_*`) > project `./regulog.toml`
  > user `~/.regulog/config.toml` > defaults.
- Capability gating: optional extras (`search`, `pipeline`, `runtime`, `llm`, `integrations`,
  `all`) install hints surface when their command is invoked without the dependency present.
- Stable exit-code policy: `0` compliant, `1` non-compliant, `2` invalid input,
  `3` capability missing.
- Console script entry-point `regulog = "regulog_cli.app:main"`.

### Removed
- The legacy three-script `regulog-process`/`regulog-verify`/`regulog-quality` argparse setup is
  superseded by `regulog <subcommand>`. The legacy scripts remain available in the parent
  `regulog` distribution until the cleanup phase removes them.
