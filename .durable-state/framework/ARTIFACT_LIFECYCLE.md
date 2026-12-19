# Bounded Generated Artifacts

Status: **normative for framework 1.2.11, schema 2**

Generated output is temporary by default. Retention requires a specific consumer
or preservation reason. Current usable builds remain available, and required
historical baselines are protected explicitly.

Capture the information needed by the current verification or review. Treat raw
generated output as temporary unless a named consumer, current build role,
reproducibility requirement, or explicit preservation constraint requires
retention. Preserve decisive results, commands, identities, limitations and
required evidence; do not preserve every intermediate file merely because it
was generated. Complete all consumers and preserve required artifacts before
disposing of owned scratch output.

## Outcomes and payloads are different

Historical PASS and FAIL results, contradictory observations, accepted human
decisions, decisive failure witnesses, commands and candidate identities remain
truthful and traceable. Their immutability does not require indefinite retention
of every raw payload. Disposing of redundant raw data must not cherry-pick
favourable observations, hide a failure, rewrite a fingerprint, or claim a
missing required artifact is preserved. Record a disposal when an existing
evidence locator would otherwise misleadingly promise accessible bytes.

Existing explicit preservation contracts remain binding until deliberately
revised. An accepted exact-original-media, executable, dependency, or baseline
requirement is not silently waived by upgrading the framework.

## Four storage roles

These are storage classifications, not new phases, task states, or a second
project-management ledger. Use existing build/testing documentation and the
relevant task or evidence record.

| Role | Treatment |
| --- | --- |
| Execution scratch | Isolated output for a running test or analysis. Dispose after its consumers finish and the required result is recorded. |
| Pending review or diagnosis | Keep selected clips, images, traces or inputs for a named unresolved consumer. Release or promote them when that consumer is resolved. |
| Retained evidence/reference | Preserve the exact selected package required by an accepted result, regression baseline, reproducibility need or preservation constraint. Record purpose and location. |
| Reusable build/tool output | Keep current usable configurations and explicitly required comparison builds. Reuse compatible trees; retire superseded ones when their role ends. |

A failed run is an outcome, not automatically a permanent-retention class. A
successful run may still have a pending human consumer. A generic `EVIDENCE`,
failure, or pin flag needs a specific consumer or preservation reason; it must
not become an ordinary unlimited exemption. Reconcile legacy flags explicitly,
without overriding existing accepted pins.

## Scratch and persistent review targets

Reserve these project-root paths for generated output. The augmented starter
ignores them. Existing projects must review their own ignores before use:

```gitignore
/.dsm-scratch/
/.dsm-runs/
/.dsm-review/
/.experience-index/
/experience-index.sqlite
/experience-vectors.bin
```

Use `.dsm-review/` only on persistent storage. Protect access to private
review files. Validation checks the Git index for these paths (`E064`).
Inspect staged changes for other generated output, including project-specific
locations. A conflict requires review; preserve existing evidence, history,
stores and unknown files. An update grants no permission to delete anything.

Use an owned, ignored, project-scoped scratch root such as
`build/test-artifacts/work/`, or a configured external scratch root. Use fresh
isolated workspaces. `TemporaryDirectory(dir=...)` is suitable when all consumers
finish in that scope and interruption/failure handling preserves required
diagnostics. Ignored status is not proof of ownership or disposability.

Media presented for human review must survive the agent stopping, the session
ending and a reboot. Before reporting a path, promote the selected files to a
persistent, project-declared review location outside disposable scratch. Record
the gate/consumer, exact target identity, location and release condition. Verify
the copy before removing its scratch original. System `/tmp`, a scoped temporary
directory, and a reboot-cleared location are not pending-review storage.

An unresolved human-review target has no silent wall-clock expiry. Keep it until
the review is accepted, rejected, cancelled or explicitly superseded, then
retain the agreed evidence or release the review-only copy. A screenshot does
not become permanent evidence merely because it was generated.

```text
generate in owned scratch -> automated consumers -> promote selected review files
-> record results and identities -> release unnecessary intermediates
-> human decision -> retain agreed evidence or release review-only files
```

## Reduce peak output without weakening verification

Prefer bounded data flow: generate one full-fidelity fixture, run its existing
independent consumers, record its result and required identity, retain only what
later consumers need, then dispose of the owned raw file before the next
fixture. Keep multiple fixtures together only when comparison or review needs
them. Separate numerical validation from optional diagnostic capture. Routine
tests should not generate review videos or full source/binary snapshots without
a consumer.

A storage-only change must not reduce sampling, floating-point precision,
simulation duration, assertions, independent metering, or acceptance criteria.
Streaming validation requires evidence that it preserves the existing oracle.
Storage exhaustion, truncated output and incomplete consumers are incomplete
verification, never PASS.

## Current builds and required historical references

Keep the current usable build for each actively used configuration, the previous
usable build while its replacement is unverified, and explicitly required
reference builds. Normal, sanitizer, client and headless configurations may
genuinely differ. A new milestone or request group is not by itself a reason
for another permanent tree. Reuse compatible configurations, including fetched
dependencies where supported by the build system.

Determine "current" from actual build commands and the active contract, never
mtime, a `build` prefix, or the largest milestone number. Before retiring a
configuration, identify its replacement and verify no current or historical
consumer still needs its exact executables, inputs, sanitizer setup or restore
dependencies. Keep this concise declaration in existing build/verification docs:

```text
configuration / command / usable location and identity / role / owning consumer
normal       / ...     / build-r16, <identity>           / current / active work
sanitizer    / ...     / build-r15, <identity>           / required reference
                                                         / historical R15 verifier
```

R16 being current does not make R15 disposable when R15 serves a required
historical verifier. Unknown role is a reason to investigate, not delete.

## Admission and bounded output

Initial configurable defaults (binary units), to be adjusted to the workload:

| Control | Default |
| --- | --- |
| Estimate additional peak output | At 256 MiB or more, and at the start of a new capture campaign |
| Ordinary scratch peak | 2 GiB per run |
| Unpinned diagnostic/provisional pool | 5 GiB per project, excluding explicitly retained evidence and active builds |
| Filesystem headroom after estimated additional peak | At least 10 GiB before a large run |

Declare a larger workload bound and reason when needed. Count interrupted and
unresolved provisional runs against the pool. Exceeding a bound must cause
action: dispose of eligible owned scratch, choose an approved output location,
or stop new output. A warning or routine override is insufficient. Protected
review/evidence files cannot be deleted to meet a budget; resolve retention
deliberately or declare a justified allowance. Moving every ordinary run to a
protected role is not a bounded lifecycle.

Check before admission and at bounded producer boundaries; stop further output
when measurements exceed the declaration or capacity. Account for concurrent
producers using existing orchestration, or serialize large captures sharing the
constrained storage. Distinct agents must not each spend the same free space.
Use cheap filesystem checks and measurements of declared output roots, not
recurring home-directory inventories. These are cooperative runner safeguards,
not filesystem quotas or a distributed reservation service.

### Small framework helper

`artifact_workspace.py` is an optional Python component, not a replacement test
runner or retention database. Existing project helpers may adapt to it or
implement the same contract instead of introducing overlapping systems.

```python
from artifact_workspace import ScratchWorkspace

# The ignored pool's parent and persistent review/receipt parents already exist.
with ScratchWorkspace(pool, expected_peak_bytes=100_000_000,
                      consumers={"independent-meter"}) as work:
    with work.writer():
        generate_one_fixture(work.path / "capture.wav")  # synchronous/joined
    measurements = independent_meter(work.path / "capture.wav")
    work.consumer_done("independent-meter")
    # Only if this file has a later consumer:
    work.promote_file("capture.wav", review_target, role="pending-review",
                      consumer="M05-R2-H01", reason="listen to this candidate")
    work.finalize(receipt_path, outcome="PASS", command=actual_command,
                  identity=candidate_identity, summary=measurements,
                  limitations=["human listening still pending"])
```

Load the installed module by adding `.durable-state/framework/` to the runner's
Python module path (for example `PYTHONPATH=.durable-state/framework`). All paths
are explicit. Use `Limits` to configure byte bounds and `capture_campaign=True`
to require headroom even below the large-output trigger. `check_capacity()`
checks measured usage between bounded chunks; `writer()` checks before/after a
synchronous producer and prohibits finalization while a registered writer is
active. The runner must stop/join every writer and descendant before scope exit;
the helper does not supervise detached processes or impose a kernel quota.

The helper creates its own previously absent pool and fresh run directories,
refuses unmarked existing roots and symlink/traversal paths, and serializes use
of one pool with a non-blocking advisory lock. Use one shared pool per constrained
storage domain, or serialize distinct pools in existing orchestration. It only
removes the workspace created by the current invocation. It never reaps old
runs, builds, arbitrary directories, or legacy output. Unknown entries stop
admission. Selected regular files can be copied with no overwrite and a verified
SHA-256 to persistent review/evidence destinations outside the pool.

Explicit consumer completion, quiescent writers, verified promotions and a
durable no-overwrite result receipt outside the pool precede scratch removal.
A FAIL may be finalized after those obligations are met; failure is not an
automatic permanent pin. Missing finalization, interruption and receipt-write
failure leave diagnostics in the pool. Capacity failure cannot be finalized as
PASS; record INCOMPLETE. Reconcile abandoned provisional runs deliberately under
the cleanup procedure below. The DSM validator remains read-only. It reads
referenced records and hashes a selected `sha256:` review file on request.
It never cleans output or hashes whole build directories as review targets.

## Optional archives and restoration

Archive selected evidence/references, not every disposable output. Record:

```text
purpose / owning requirement
original artifact identity
host and archive location
required files or package
verification result
restore procedure
```

Distinguish hosts such as `wilco2` and `wilco3`; `/mnt/data18tb` alone is not a
locator. Verify at promotion, transfer and restoration boundaries, not through
full-history checksum audits on every edit. Restore and check required bytes
before running a path-dependent historical verifier. A hash without accessible
bytes is not a restoration strategy; an absent optional file cannot establish a
preservation PASS. Keep required local dependencies until a verified replacement
actually satisfies their consumer.

## Adoption and retroactive cleanup

Updating the framework only replaces framework-owned files. Each project must connect
its major producers to this lifecycle, declare build roles and reconcile legacy
retention flags. New ordinary output uses the bounded lifecycle immediately;
existing preservation contracts remain protected.

Adoption also includes a bounded retroactive cleanup of development artifacts
accumulated under older policy. Use the existing task/evidence records and
build/verification docs, not a new ledger or a machine-wide garbage collector:

1. Read active contracts, pending human/diagnostic consumers, explicit pins and
   historical verifier dependencies. Inspect actual producer/build commands.
2. Inventory only this project's declared generated-output roots and explicitly
   configured external roots. Measure by root/run/configuration; stop writers
   before cleanup. Do not infer ownership from names, extensions, `.gitignore`,
   lack of text references, age or milestone numbers. Do not traverse nested
   repositories, mounts or symlinks as if they were ordinary owned files.
3. Assign the four roles. Record current usable configurations, unverified
   replacements and exact required references, including R16-current/R15-required
   cases. Identify pending review files and retained packages with their owning
   requirement and accessible location. Investigate unknowns; leave unresolved
   ownership or retention candidates in place and report the specific blocker.
4. Before deleting legacy output, record the explicit reviewed candidate paths,
   ownership evidence, reason it is disposable and protected exclusions. Select
   only confirmed redundant scratch, resolved review copies, unneeded traces or
   recordings, and superseded builds with verified usable replacements. Preserve
   truthful PASS/FAIL summaries, contradictions and decisive witnesses first.
   Do not use the scratch helper to claim or delete pre-existing directories.
5. Perform project-scoped cleanup on that reviewed set after verifying no active
   writer/consumer needs it. Archival is optional; when it is needed, verify the
   package and restoration before relying on it. Existing accepted permanent
   pins require explicit revision before removal, not a generic cleanup waiver.
6. Verify current build usability, protected references and pending review targets
   afterward with bounded checks appropriate to their consumers. Report before/
   after usage, measured reclaimed bytes, remaining roles and unresolved items.
   Do not claim cleanup complete from a framework update, a hash alone, or a
   directory-name heuristic. Run focused lifecycle tests and state validation.

Do not repeat a previously completed cleanup of unchanged roots or reopen all
historical experiments. Reconcile outstanding accumulated output and changed
rules. See `ADOPTING_1_2_6.md` in the central repository for the copy-ready update
and retroactive-cleanup prompt.
