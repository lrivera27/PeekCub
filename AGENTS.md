# PeekCub engineering rules

## Language and scope

- [PY-01] Use Python 3.11+ throughout - Keep source and portable behavior consistent.
- [PY-02] Use the standard library, local Git and bundled browser assets. No dependencies, Node, installs, downloads or remote services for normal operation. Isolate optional updates. Put only PeekCub.pyzw in the Windows ZIP. Ship only production modules, bundled viewer and skill template. Exclude tools, tests, caches, personal data, docs, benchmarks and external libraries - Keep core workflows offline.
- [PY-03] Never evaluate supplied text as code. Use argument vectors with shell disabled. Read Git objects and manifests as data - Keep reviewed files outside the execution boundary.
- [PY-04] All Python must be statically typed, including private helpers, scripts, generated code, examples and tests. Annotate parameters and return types, including `-> None`. Annotate fields, module data and values from untyped boundaries. Allow precise local inference - Keep every operation type-checkable.
- [PY-05] Use `pathlib.Path`, explicit UTF-8 text I/O and `sys.executable` for Python subprocesses - Support different machines, paths and Python installations.
- [PY-06] Use named dataclasses for structured requests and results and `TypedDict` for serialized mappings. Give mutable dataclass fields a `default_factory` - Keep data shapes and ownership explicit.
- [PY-07] Keep strict type hints without `Any` or blanket ignores. Check annotations with the offline tests. Run strict mypy only when already available independently, never install or require it - Preserve typing without external dependencies.
- [PY-08] Open the viewer in an installed browser app window with a local session. Preserve browser, printed-link and restart modes - Support standalone launch.

## Vertical slices

- [ARCH-01] Keep each operation and its supporting code together in its feature slice - Make behavior and dependencies easy to trace.
- [ARCH-02] Translate CLI arguments or HTTP requests at the boundary and present results there. Call the same underlying workflow from each entry point - Keep behavior consistent across interfaces.
- [ARCH-03] The command is the root coordinator. Its `run()` may call use cases directly and coordinate sibling orchestrators. Orchestrators call use cases through `Execute()`. Never call a command or another orchestrator from an orchestrator - Keep the call graph shallow.
- [ARCH-04] Give each use case one operation. Each use case, orchestrator and processor must expose exactly one public method. Use `Execute()` for a use case, `Orchestrate()` for an orchestrator and `Process()` for a processor. Use these exact names and capitalization. Keep all other methods private with a leading `_` - Give callers one unambiguous entry point per role.
- [ARCH-05] Call one use case directly. Introduce an orchestrator when several use cases form a workflow - Keep simple paths short.
- [ARCH-06] Keep `main()` or `__main__.py` focused on dispatch. Put command-specific parsing and reporting in the owning slice - Make the entry point easy to scan.
- [ARCH-07] Name packages for features and operations, for example `story/`. Keep workflow entry points at the feature root and single-operation features flat - Make related code easy to find.
- [ARCH-08] Share comparison rules across the dashboard and Story commands. Validate worktree identity before reading live content - Keep reviews attached to the intended checkout.
- [ARCH-09] Report progress and outcomes from operation results through one reporting path - Avoid rerunning steps to reconstruct what happened.
- [ARCH-10] Introduce a session only for state that spans interactions. Keep progress scoped to one run. Sessions may call an orchestrator or use case directly - Prevent concurrent runs from sharing mutable state.
- [ARCH-11] Check imports and callers before moving code. Keep shared rules in the narrowest package that owns them - Avoid duplication and unnecessary dependencies.
- [ARCH-12] Start with private helpers prefixed with `_`. Extract a module or class when a group of rules has a distinct responsibility - Keep sequencing and failures visible to the reader.
- [ARCH-13] Pass collaborators explicitly through function parameters or constructors. Wire simple dependencies at dispatch and assemble larger workflows in the command's `create()` factory - Avoid global state and hidden dependencies.
- [ARCH-14] List production files in assets/bundle.json. Share one packer across local builds and verified updates - Reject unsupported layouts before installation.
- [ARCH-15] A use case must never call a command, orchestrator or another use case, directly or through a callback. Extract shared rules into helpers - Keep coordination in one place.
- [ARCH-16] Limit `run()` and `Orchestrate()` to coordination and guards. Commands handle input and reporting. Orchestrators sequence operations and pass results between them - Keep application workflows independent of the interface.
- [ARCH-17] Write every `Execute()`, `Orchestrate()` and `Process()` as a flat sequence of named steps at one level of detail. Check each result immediately and exit on failure. Keep routing visible. Extract implementation details into the owning use case's private methods - Let readers follow the entire operation from top to bottom.
- [ARCH-18] Check each result in the caller before passing it on. Keep domain validation inside the operation that owns the rule - Prevent one operation from relying on another's failure format.
- [ARCH-19] Pass a batch to its owning use case. Handle iteration, concurrency and ordered error selection there. Never hide `Execute()` calls in callbacks - Keep batch outcomes predictable.
- [ARCH-20] Use descriptive snake_case names for orchestrator parameters and variables, such as `watch_orchestrator` - Identify the workflow at the call site.
- [ARCH-21] Before delegating, the caller must know that the operation applies, that its prerequisites are met and how to handle each expected outcome. Orchestrators and processors must skip inapplicable work, stop on missing required input and propagate failures they cannot resolve. Preserve the call boundaries in ARCH-03 and ARCH-15 - Avoid invoking operations that cannot do useful work.
- [ARCH-22] Select the operation in the caller and pass only the inputs it needs. Keep domain validation inside the selected operation. If a use case starts with a series of guards that reject unrelated modes or return without doing work, move those routing decisions to the caller - Keep each use case focused on its operation.
- [ARCH-23] Each use case implements the structural `UseCase[Request, Output]` contract with one typed `Execute(request) -> Result[Output]`. Return `Success(value)` or `Failure(reason)`. Use a named request for multiple inputs and a named result for multiple outputs - Make failures and handoffs explicit without a dependency on the viewer.
- [ARCH-24] Keep orchestration to direct `Execute` calls, named results, routing guards and returns. Join independent values in a named request at their consumer. No private orchestration helpers, callbacks, inline calculations or carrying unrelated fields through earlier steps - Show exactly which work depends on which result.
- [ARCH-25] Put a short `#` comment immediately above each workflow call in commands, handlers, sessions, processors and orchestrators. Label the main stages in each `Execute`. Explain the purpose of the step in domain terms - Make the sequence readable on its own.
- [ARCH-26] Use the suffixes `Command`, `Processor`, `Orchestrator` and `UseCase` for workflow roles. Place the public operation before its private steps in reading order. Keep related request and result types in the operation's module or folder. Reserve `shared/` for support used by siblings - Keep each responsibility easy to locate.
- [ARCH-27] Parse once at the lowest level serving all consumers. Dispatch constructs the selected command. Use a command factory for larger graphs and inject concrete operations. Share stateless rules as functions and keep mutable session state local - Avoid speculative layers, hidden dependencies and unnecessary startup work.

## Explicit flow

- [EF-01] Validate inputs early and use guard clauses before accessing optional values - Keep the main path clear.
- [EF-02] Return expected failures as values. Catch specific exceptions at the boundary that can explain or recover from them - Keep actionable failures visible.
- [EF-03] Use `None` for absence and distinguish it from empty values, zero and `False` - Preserve the meaning of optional settings.
- [EF-04] Name meaningful decisions and transformations. Keep related statements together and separate distinct stages with a blank line - Make execution order easy to follow.
- [EF-05] Use named constants for domain rules and include units where needed - Make limits and timeouts understandable.
- [EF-06] Always use early exits. Use `return`, `continue` or `break` as soon as a path is complete or cannot proceed. Never nest an `if` inside a conditional branch or wrap the remaining steps in an `else` after an exit. Extract a private helper when a decision needs its own guards - Keep the main path flat and visible.
- [EF-07] Leave caller-owned requests and collections unchanged. Return verified partial work only to the reporting boundary that understands it. Preserve input order and stop dependent work on failure - Avoid hidden state changes and duplicate reporting.
- [EF-08] Catch only expected, specific failures near the operation that can explain them. Log unexpected exceptions at the outer command, request or worker boundary and report a safe error. Let cancellation propagate - Keep internal failures out of normal responses.

## Git review

- [GIT-01] Keep review read-only. Preserve staged, unstaged, untracked, deleted and pinned comparisons, ordering and partial results - Show edits before commit without disturbing Git state.
- [GIT-02] Request counts before detail, reuse unchanged versions and bound file pages. Preserve story IDs, baselines and reviewed marks - Avoid reading unrelated content or resetting progress.
- [GIT-03] Preserve CLI output, exit status, skill path substitution and authenticated local HTTP routes - Keep integrations working.
- [GIT-04] Verify updates before replacement, recheck identity and cancellation at publication and restore a portable copy after failed handoff - Protect working installations.

## Testing

- [TEST-01] Do not create or run benchmarks or evals. Use deterministic local Git fixtures - Keep verification repeatable.
- [TEST-02] Isolate settings, stories, update targets and repositories in temporary directories. Cover success, failure and recovery - Protect real user data.
- [TEST-03] Mirror the feature under test. Label `# Arrange`, `# Act`, `# Assert` with blank lines between stages. Exercise one behavior per test. Name the operation under test `sut`. Keep iteration and branching out of the test body, and use fixture helpers for shared preparation - Make failures attributable to a single behavior.
- [TEST-04] Run `python -I -S -B -m unittest discover -s tests` and `python -I -S -B scripts/build_app.py --windows <temporary-folder>`. Smoke-test with `--no-update-check`. When the local linter is present, run `python -I -S -B lint.py --strict` and repeat with `--archive` for each of `PeekCub.pyzw` and `PeekCub-Windows.zip`. Keep lint tooling local and ignored - Verify the standalone product from a clean checkout.

## Refactoring

- [REF-01] Start with the user operation and trace dispatch, inputs, effects, failures and reporting before moving files. Reconsider each responsibility and dependency. Migrate callers and remove superseded implementations in the same change - Avoid preserving a misplaced responsibility under a new name.
- [REF-02] Work in disjoint files or separate worktrees. Review the complete affected path after each slice, including unchanged callers, and independently verify successful and failed behavior against the baseline. Leave changes unstaged until the user asks to commit - Keep the review focused and preserve unrelated work.

## Maintaining these rules

- [DOC-01] Record settled conventions here as numbered rules with a reason - Keep guidance consistent across sessions.
