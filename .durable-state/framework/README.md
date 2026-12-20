# Versioned Durable-State Framework Payload

This directory is the replaceable, versioned payload for the
`experience-augmented` durable-state framework.

When installed in a project it lives at:

```text
.durable-state/framework/
```

Files below that directory are **framework-owned**. Project agents must not edit
them directly. Project-specific policy belongs in the project root `AGENTS.md`;
project-specific resume additions belong in the root `RUN_PROMPT.txt`; live
state remains in `PROJECT.md`, `STATUS.md`, `TASKS.md`, `milestones/`, `docs/`,
`records/`, `sources/`, `data/`, and `experiences/`.

## Release identity

`RELEASE` contains two independent versions:

```text
FRAMEWORK_VERSION
    version of the replaceable policy/prompt/schema payload

SCHEMA_VERSION
    compatibility version for project-owned durable-state structure
```

A framework-version change with the same schema may be installed mechanically.
A schema-version change requires an ordered migration and must not be applied by
blind replacement.

Projects record the installed release in:

```text
.durable-state/MANIFEST
```

The manifest also records the upstream source commit and a deterministic payload
hash. The updater refuses to overwrite locally modified framework files.

## Schema 2 executable semantics

Schema 2 preserves the bounded state model and adds mechanically supported
semantics:

```text
typed decision-shaping conclusions
explicit bidirectional requirement-to-evidence coverage
deterministic state/evidence validation
human-gate readiness and prerequisite closure
```

Framework 1.1.1 added historical follow-up IDs and provenance-bound legacy
evidence for migrations. Framework 1.1.3 added established-state enforcement
for `HUMAN_VERIFICATION`, including selected-gate disambiguation, active-request
alignment, transitive prerequisite checks, and rejection of unresolved pre-gate
machine work. Framework 1.1.4 excluded Python-generated `__pycache__/` and
`.pyc` files from payload checksums and installed snapshots, preventing
validator execution from invalidating its own immutable source-payload hash.
Framework 1.1.5 adds asynchronous external-verification contracts so an agent
can record an exact provider run and target, checkpoint, yield, and later resume
without occupying a long-running polling call. Framework 1.2.0 restricts
repository-state freshness checks to evidence required by current work or the
selected human gate, while retaining older PASS records as historical provenance.
It also defaults hosted CI to explicit integration/MVP/release boundaries.
Framework 1.2.1 corrects evidence applicability: historical requirement
dependencies no longer transitively import all preceding PASS fingerprints,
while explicit evidence reuse and current-request evidence remain freshness-
checked. A pending Next-Gate is considered for evidence selection only during
HUMAN_VERIFICATION. Framework 1.2.2 fixes the remaining case where a
pending human task belonging to the active request could import historical
evidence during FOLLOW_UP. Human-only active requests retain normal scoping
instead of triggering the missing-request conservative fallback. No schema
migration is required (schema 2 unchanged). Framework 1.2.3 adds
risk-proportionate local verification tiers and treats completed `Vxx`
tasks in the active request as historical during iteration, while enforcing
freshness for explicit current evidence reuse and selected human gates.
Framework 1.2.4 makes verification portfolios non-append-only: projects define
explicit current qualification sets, review escaped defects and cost growth,
and may consolidate, demote, supersede, or retire tests while preserving
historical evidence. The unfiltered accumulated suite is no longer implicitly
the acceptance contract. Framework 1.2.5 reconciles the entry policy and resume
prompt with that portfolio contract, protects uncertain required coverage from
automatic demotion, and scopes reviews to affected groups. It also checks
inferred single human gates and explicit transitive evidence prerequisites,
without importing historical requirement coverage. Framework 1.2.6 makes generated
output temporary by default, with explicit consumer/preservation roles, persistent
pending-review targets, protected current/reference builds and effective storage
admission. Its optional `artifact_workspace.py` owns only fresh scratch; it does
not collect legacy output or change the read-only validator. Schema 2 is unchanged.

Framework 1.2.7 tightens schema 2 validation. It rejects ambiguous evidence
values (`E078`), use of migration-only evidence for current qualification
(`E079`) and circular supersession (`E113`). Unavailable material comparisons
or fingerprints warn (`W084`) and block `--strict`. The validator uses the
Python 3.9+ standard library (`graphlib`). No project files are rewritten.

Framework 1.2.8 adds an opt-in [experience setting](SCHEMAS.md#7-experiences--selected-evaluated-precedent)
in the first `STATUS.md` YAML header. `Experience-Retrieval: ENABLED` allows
selective precedent use. Omission defaults to `DISABLED`, including after a
schema 2 update. Review any existing project-specific enablement before
upgrading. `validate --json` reports `experience_retrieval`.

Framework 1.2.9 adds [request objectives and transition checks](SCHEMAS.md#comparing-a-handoff).
The selected human gate and reused human evidence need a `Human-Target:`
(`E137`). Supply a trusted commit ID with `validate --against` to check
preservation across a handoff. Ordinary validation still works offline without
a Git baseline. Neither mode grants permission to act.

Framework **1.2.12 / schema 2** incorporates the 1.2.7–1.2.11 candidates,
including the paired shorter policy and resume instructions. Read both and
reconstruct the full ledger. Check transitive prerequisites before completion
(`E062`, `E063`) and the Git index for generated output (`E064`). The
[human review guide](HUMAN_GATE_READINESS.md) covers prior dispositions and
optional single-file review identity (`E138`, `E139`). Trusted comparisons
also preserve derived duties, flag closures for inspection (`W167`, `I167`)
and require live resolution before archival. A compatible update first runs
this validator in strict mode. It never selects a trusted checkpoint.
Use `--against` to check new evidence even on simultaneous closure,
protect pending execution identities and compare staged archive contents.
Keep the original checkpoints of completed external runs as history.

Relevant framework-owned contracts:

```text
AGENTS.md
SCHEMAS.md
ASYNC_EXTERNAL_VERIFICATION.md
HUMAN_GATE_READINESS.md
VERIFICATION_POLICY.md
TEST_PORTFOLIO.md
ARTIFACT_LIFECYCLE.md
RUN_PROMPT.txt
```

`validator.py` is part of the versioned payload. It checks mechanically decidable
state and evidence relationships without executing application commands,
operating a scheduler, or replacing human judgment.

## Project integration

A managed project root contains these markers:

```text
AGENTS.md:
    Framework-Policy: .durable-state/framework/AGENTS.md

RUN_PROMPT.txt:
    Framework-Resume: .durable-state/framework/RUN_PROMPT.txt
```

The root files remain project-owned. They load this generic framework and then
add repository-specific constraints. Project state is never regenerated from
the starter template during an update.

## Commands

From a checkout of `durable-state-machine`:

```bash
./bin/durable-state status /path/to/project
./bin/durable-state install /path/to/project
./bin/durable-state update --dry-run /path/to/project
./bin/durable-state update /path/to/project
./bin/durable-state migrate --dry-run /path/to/project
./bin/durable-state validate /path/to/project
./bin/durable-state validate --strict /path/to/project
./bin/durable-state validate --json /path/to/project
./bin/durable-state fingerprint /path/to/project
./bin/durable-state scan /path/containing/repos
```

`install`, `update`, and `migrate` manage only `.durable-state/framework/` and
`.durable-state/MANIFEST`. They do not rewrite project-owned state. `migrate`
will finalize only the reviewed schema-1 to schema-2 migration and only after the
current validator accepts the project-owned files in strict mode.

Use a clean central checkout at the reviewed release commit. Inspect status,
dry-run the update, and check the project's wrapper rules, version pins,
evidence and approval scope before applying it. Follow the reviewed
migration guide when `status` reports `MIGRATION_REQUIRED`.

## Artifact lifecycle adoption (1.2.6)

Read `ARTIFACT_LIFECYCLE.md`. Connect major producers through the existing runner
or the optional Python `artifact_workspace.py` component; declare current usable
builds and required historical references in existing project docs. Default limits
are 2 GiB run scratch, 5 GiB provisional pool, and 10 GiB headroom for large output
(256 MiB trigger) or capture campaigns, configurable to the declared workload.
Pending human-review media belongs in persistent storage, not disposable scratch.

An update does not itself control old producers or clean accumulated artifacts.
Adoption includes a bounded, ownership-reviewed retroactive cleanup of confirmed
disposable project output, with current/reference builds, pending consumers and
existing preservation contracts protected. Use the central repository's
`ADOPTING_1_2_6.md` prompt. Project helpers may implement the same contract instead
of layering a second retention system. The updater does not delete project data.
