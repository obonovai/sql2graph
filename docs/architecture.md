# Architecture

**Why `sql2graph` is built the way it is: the reasoning behind the
generate-validate-fix loop and its extension points.**

This document explains the *why* behind the design decisions in `sql2graph`.

## Scope

This page owns: the design rationale; the loop's state lifecycle and
escalation logic; prompt strategy and per-query assembly; the extension-point
philosophy; known limitations. Related topics live with their owners:

- [api.md](api.md): the public surface those decisions produce, with
  signatures.
- [validation/modes.md](validation/modes.md): choosing a validation mode;
  [validation/syntax.md](validation/syntax.md): the grammar tier's internals.
- [mapping/builder.md](mapping/builder.md): the DDL-to-mapping pipeline this
  page only motivates.
- [extending.md](extending.md): the step-by-step recipes for the extension
  points described here.
- [../README.md](../README.md): setup and usage; [README.md](README.md): the
  full doc map.

---

## Design goals

The framework deliberately optimises for four properties, in this order:

1. **Separability of concerns at the configuration boundary.** The three
   external resources the framework depends on (a relational-to-graph
   *mapping*, an *LLM provider*, and optionally a *graph database server*
   for validation) are orthogonal. A schema mapping is deployment-invariant;
   an LLM provider is mapping-agnostic; a server is LLM-agnostic. The
   framework reflects this by giving each its own typed configuration
   class and its own YAML subdirectory (`examples/mappings/`,
   `config/models/`, `config/servers/`), and by combining them through
   explicit constructor arguments to `SQLTranslator` rather than a single
   conflated config blob. An
   earlier revision of the project used one Pydantic super-config
   (`AppConfig`) that fanned out all three concerns into one file, which
   required N × M × K example files to demonstrate the cross-product of
   options. The current layout demonstrates the cross-product at the
   directory level instead.

2. **Simplicity over framework ceremony.** The full generate-validate-fix
   loop is implemented as a single `while` loop in
   `src/sql2graph/engine/translator.py`. Comparable LLM-feedback-loop projects
   in this space typically reach for LangGraph + LangChain + a tracing
   layer, easily ten heavy dependencies. For one retry edge a plain
   `while` loop with explicit state is shorter, easier to trace through,
   and has an order of magnitude less import surface.

3. **Extensibility via `Protocol`, not inheritance.** Python's
   `typing.Protocol` (PEP 544) gives structural subtyping without forcing
   implementations to import a base class. A future `GremlinTarget` or
   `SparqlValidator` can live in a separate package without any import
   coupling to `sql2graph` core.

4. **Strict typing end-to-end.** `mypy --strict` is enforced in
   `pyproject.toml`. Pydantic validates every external input (mapping,
   model config, server config) at the boundary; downstream code may
   assume validity. This is what makes the discriminated-union dispatch
   pattern (see below) sound: the literal field that selects the subclass
   is checked at load time, so subsequent `isinstance` branches are
   exhaustive without runtime defensive code.

---

## The orthogonality commitment

The clearest statement of the framework's central design choice is this:

> A schema mapping says *what your data looks like*. A model config says
> *who will translate it*. A server config says *which deployment will
> validate the result*. These three answers are independent of each
> other, and the framework keeps them in three separate places.

The library mirrors this commitment in code: there is no single
`AppConfig`-like object. The three concerns are loaded by three different
functions (`SchemaMapping.from_yaml`, `load_model_config`,
`load_server_config`), instantiate three different families of components
(`SchemaMapping`, `LLMClient`, `QueryValidator`), and meet only inside
`SQLTranslator.__init__`. Removing the super-config gives each piece
independent testability: a unit test can construct a `SQLTranslator`
against an in-memory fake LLM and a real syntax validator with no YAML
files involved (see the `ScriptedLLM` double in `tests/unit/_doubles.py`).

---

## Module responsibilities

| Module | Purpose | Key public API |
|---|---|---|
| `mapping.py` | Parse and validate the schema mapping YAML. | `SchemaMapping.from_yaml(path) -> SchemaMapping`, `NodeMapping`, `EdgeMapping`, `SemanticType` |
| `sql_features.py` | Parse the SQL once (sqlglot); detect operation clusters, source tables, and column refs. | `SqlFeature`, `SqlAnalysis`, `analyze_sql`, `detect_features`, `ALL_FEATURES` |
| `engine/preflight.py` | Input-side gate run before the loop: parse / unmapped-table / unmapped-column policy. | `PreflightAction`, `evaluate_preflight`, `find_unmapped_tables`, `find_unmapped_columns`, `build_rejected_result` |
| `engine/state.py`   | Loop-internal state + public result. | `TranslationState`, `TranslationResult` |
| `engine/events.py`  | Typed iteration events emitted by the loop. | `GeneratedEvent`, `ValidatedEvent`, `FixGeneratedEvent`, `StalledEvent`, `MaxIterationsReachedEvent`, `ParseFailedEvent`, `UnmappedTablesEvent`, `UnmappedColumnsEvent`, `CompletedEvent`, `TranslationEvent`, `EventHandler`, `ConversationCallback` |
| `engine/prompts.py` | Assemble system/generate/fix/escalation prompts + stall helpers. | `build_system_prompt`, `build_generate_prompt`, `build_fix_prompt`, `build_escalation_prompt`, `format_schema_context`, `normalize_query`, `error_signature` |
| `_env.py` | YAML env-var interpolation helper. | `interpolate_env` (internal) |
| `llm/__init__.py` | LLM Protocols + discriminated-union config + factories. | `LLMClient`, `AsyncLLMClient`, `StreamCallback`, `ModelConfig`, `VALID_PROVIDERS`, `load_model_config`, `make_llm`, `make_async_llm` |
| `llm/ollama.py`   | Wrap `ollama.Client` / `ollama.AsyncClient` (handwritten retry/backoff). | `OllamaConfig`, `OllamaLLMClient`, `AsyncOllamaLLMClient` |
| `llm/anthropic.py`| Wrap `anthropic.Anthropic` / `AsyncAnthropic` (direct API) + prompt caching. | `AnthropicConfig`, `AnthropicLLMClient`, `AsyncAnthropicLLMClient` |
| `llm/usage.py` | Backend-agnostic token accounting; the value returned by `chat`. | `TokenUsage`, `ChatReply` |
| `targets/__init__.py` | Target-language Protocol + factory. | `TargetLanguage`, `make_target`, `VALID_TARGETS` |
| `targets/cypher.py`, `targets/aql.py`, `targets/gremlin.py` | Per-language prompt sections + query extractor (AQL also supplies a clause-ordering `repair_hint`). | `CypherTarget`, `AqlTarget`, `GremlinTarget` |
| `targets/_rules.py` | Shared prompt-section scaffolding rendered uniformly for all three targets. | `BaseRules`, `FeatureRule`, `compose_section`, `extract_query` |
| `validators/__init__.py` | Validator Protocols, factories, mode helpers, `ServerConfig` union. | `QueryValidator`, `AsyncQueryValidator`, `ServerConfig`, `load_server_config`, `make_validator`, `make_async_validator`, `valid_modes_for_target`, `resolve_validation_mode`, `VALID_VALIDATION_MODES`, `TARGET_SERVER_TYPE` |
| `validators/noop.py` | Pass-through (sync + async). | `NoopValidator`, `AsyncNoopValidator` |
| `validators/_grammar/` | Shared ANTLR parse routine + committed parsers generated from the vendored grammars in `validators/_grammar/sources/`. | `parse_errors` |
| `validators/cypher/{syntax,server}.py` | Grammar (Neo4j `Cypher25`) + `EXPLAIN` validation (sync + async). | `CypherSyntaxValidator`, `CypherServerValidator`, `Neo4jConfig` |
| `validators/gremlin/{syntax,server}.py` | Grammar (TinkerPop `Gremlin.g4`) + Gremlin Server script submission (sync + async). | `GremlinSyntaxValidator`, `GremlinServerValidator`, `GremlinConfig` |
| `validators/aql/{syntax,server}.py` | Grammar (hand-ported ArangoDB) + `db.aql.validate` validation (sync + async). | `AqlSyntaxValidator`, `AqlServerValidator`, `ArangoDBConfig` |
| `validators/provision/` | Managed (auto-provisioned) validators via `testcontainers`: spin up a throwaway DB, validate, tear down. | `ManagedServerValidator`, `AsyncManagedServerValidator` |
| `engine/translator.py` | Orchestrate the loop (sync). | `SQLTranslator(...)` |
| `engine/async_translator.py` | Async sibling of `engine/translator.py`. | `AsyncSQLTranslator(...)` |
| `mapping_builder/` | Bootstrap a first-draft `SchemaMapping` from SQL DDL (extract → project → LLM-refine). | `build_mapping`, `build_mapping_async`, `BuildResult`, `CoverageReport`, `RelationalSchema`, `extract_schema_from_ddl`, `project_to_mapping`, `mapping_to_yaml`, `diff_mappings` |

All three targets ship a grammar-based syntax validator: Cypher and Gremlin use
each engine's own published grammar, AQL uses a hand-port of ArangoDB's parser.
They are documented in detail, with the parser-regeneration steps, in
[validation/syntax.md](validation/syntax.md). The `mapping_builder/` subpackage
has its own reference in [mapping/builder.md](mapping/builder.md), and the
extension points (adding a target language or LLM provider) are walked through in
[extending.md](extending.md).

---

## Pre-flight gate (input side)

The generate-validate-fix loop validates the LLM's *output*. A separate
**pre-flight gate** (`src/sql2graph/engine/preflight.py`) validates the *input* before
any LLM call, so a query that cannot translate faithfully is rejected cheaply
rather than burning a generation. Both translators call `evaluate_preflight`
identically at the top of `translate()`, before the timer starts.

Three checks run in order and **at most one fires**:

1. **Parse failure** - `analyze_sql` could not parse the SQL. Default action
   `WARN`: translate anyway, because sqlglot is dialect-flexible and can
   false-fail on valid-but-exotic SQL.
2. **Unmapped tables** - the SQL reads tables with no node/edge in the mapping.
   Default action `REJECT`: with no mapping the LLM has nothing to translate
   them *to*.
3. **Unmapped columns** - the SQL names a column of a *mapped* node table that
   the mapping does not expose. Default action `REJECT`: there is no graph
   property to map it to. The check is conservative (only columns confidently
   attributed to a node source-table), so false positives are rare.

Each check's policy is a `PreflightAction` (`IGNORE` / `WARN` / `REJECT`), a
constructor argument on both translators (`parse_error_action`,
`unmapped_tables_action`, `unmapped_columns_action`). A `REJECT` returns a
terminal `TranslationResult` with the matching `status`
(`parse_error` / `unmapped_tables` / `unmapped_columns`), `generated_query=None`,
and zero `token_usage`; a `WARN` emits the corresponding event and proceeds,
and the flagged names still surface on `TranslationResult.unmapped_tables` /
`unmapped_columns`. The gate emits one of `ParseFailedEvent`,
`UnmappedTablesEvent`, or `UnmappedColumnsEvent` so an observer sees why the
input was flagged.

---

## Mapping builder

The library can also generate a *first-draft* schema mapping from SQL
`CREATE TABLE` DDL (`src/sql2graph/mapping_builder/`), so the schema mapping
need not be written entirely by hand. Three stages:

1. **Extract** - parse the DDL into a dependency-free `RelationalSchema` IR
   (via sqlglot).
2. **Project** - apply deterministic relational→graph heuristics (tables→node
   labels, foreign keys→edges, junction tables collapsed into edges) to produce
   a skeleton mapping that is *valid by construction*, plus a `CoverageReport`.
3. **Refine** - a *guarded* LLM pass that may only **rename** labels, edge types,
   and property keys. A preservation guardrail rejects any structural change and
   falls back to the deterministic skeleton on violation.

This mirrors the translator's own generate-then-check discipline: an LLM
proposes, a deterministic guard verifies. The full reference - the `BuildResult`,
the guardrail, and a worked example - is in
[mapping/builder.md](mapping/builder.md).

---

## State lifecycle

All state lives in `TranslationState` (`engine/state.py`). Here is how fields
mutate through a run.

### Successful run (no fixes needed)

| Step | `messages` | `generated_query` | `validation_iteration` | `validation_passed` | `final_status` |
|---|---|---|---|---|---|
| 0. Init                       | `[]`                  | `None`        | `0` | `False` | `"pending"` |
| 1. After system prompt        | `[sys]`               | `None`        | `0` | `False` | `"pending"` |
| 2. After user prompt          | `[sys, user]`         | `None`        | `0` | `False` | `"pending"` |
| 3. After LLM call + extract   | `[sys, user, asst]`   | `"MATCH ..."` | `0` | `False` | `"pending"` |
| 4. Iter 1: validate OK        | `[sys, user, asst]`   | `"MATCH ..."` | `1` | `True`  | `"success"` |

### Failed run (reaches max iterations)

With `max_iterations = 3`:

| Step | `messages` length | `validation_iteration` | `validation_errors` | `final_status` |
|---|---|---|---|---|
| Iter 1 validate: fails | 3 | 1 | `[err_a]` | `"pending"` |
| Iter 1 fix + regen     | 5 | 1 | `[err_a]` | `"pending"` |
| Iter 2 validate: fails | 5 | 2 | `[err_b]` | `"pending"` |
| Iter 2 fix + regen     | 7 | 2 | `[err_b]` | `"pending"` |
| Iter 3 validate: fails | 7 | 3 | `[err_c]` | `"max_iterations_reached"` |

The loop uses one iteration *slot* per `validate` call, so N iterations
correspond to N `validate` calls and (N − 1) fix attempts. The final
iteration does not get a fix pass because there is no point retrying
without validating it again.

### Stall detection and escalation

A fix iteration that changes nothing is a fixed point the plain loop cannot
leave: at low temperature the model reproduces its previous answer from a
history that now contains several copies of that answer and its error. The
loop therefore tracks progress between iterations
(`src/sql2graph/engine/translator.py`): a stall is declared when the new
candidate normalizes to the previous one (`engine/prompts.py::normalize_query`)
or the validator returns the same error signature twice running
(`engine/prompts.py::error_signature`).

On the first stall the loop escalates exactly once. The escalation re-asks
from a deliberately **fresh** context: the system prompt plus a single
self-contained corrective turn
(`engine/prompts.py::build_escalation_prompt`), discarding the
repetition-poisoned fix history (the full record still keeps the turn). The
call runs at the higher `escalation_temperature` (default `0.6`) because a
near-greedy retry over the same context would land in the same place. (Newer
Claude models accept no `temperature`, so for them the escalation differs only
by its fresh context and corrective prompt; see
[configuration](configuration.md).) The
target language may inject a clause-specific `repair_hint` for the reported
errors, which *replaces* the default "fix only the reported errors, don't
restructure" instruction; `AqlTarget` uses this for the
`RETURN`-must-be-last ordering trap. A second stall after the escalation
ends the translation early with `status="stalled"` rather than burning the
remaining iterations. This is what stops small local models (notably
`qwen3-coder`) from looping on identical invalid output.

---

## Async path

`AsyncSQLTranslator` lives next to `SQLTranslator` in
`src/sql2graph/engine/async_translator.py` and exposes the same surface (same
constructor parameters, same `translate()` return type, same iteration
semantics) with `await` at the LLM and validator call sites. Both
translators co-exist; the sync path stays the default for scripts and
notebooks.

**Why bother, given that the loop is sequential per translation?** A
single translation will not finish faster under async: each iteration's
`chat → validate → fix` chain genuinely depends on the previous result.
The wins are elsewhere:

- **UI integration.** Streamlit and other event-loop-based frontends
  cannot show progress while a blocking LLM call holds the event loop.
  An async translator yields between calls, so the UI thread keeps
  painting.
- **Concurrent translations.** A service that fields several translations
  in parallel costs one event-loop task per translation, not one thread.
- **Streaming.** Token-by-token output requires an async generator
  somewhere; the async path makes that a small extension (see "Streaming"
  below) rather than a rewrite.
- **Cancellation.** `asyncio.CancelledError` propagates cleanly through
  `await self._llm.chat(...)` if the caller decides to abandon a
  translation.

**Structural mirroring, not divergence.** The async translator's
`translate()` body is a copy of the sync one with `await` added at the
right places. The events emitted, the iteration numbering, the
`TranslationResult` produced, and even the log lines are identical. Tests
in `tests/unit/engine/` (e.g. `test_events.py`, `test_async_loop.py`)
assert event-sequence parity between the two paths against the same
scripted LLM double.

**Shared helpers prevent silent divergence in the interesting logic.**
`llm/anthropic.py` factors `_build_anthropic_kwargs`, `_log_anthropic_usage`,
and `_extract_anthropic_text` out of both sync and async `chat()`
implementations, so prompt caching, usage logging, and response extraction
have one definition each. The translator loop body is the one place that
genuinely duplicates, kept structurally identical, watched by parity
tests.

**Streaming.** When `AsyncLLMClient.chat(messages, stream_to=cb)` receives
a non-None callback, the implementation switches to the SDK's streaming
endpoint (`anthropic.messages.stream(...)` or
`ollama.AsyncClient.chat(..., stream=True)`) and calls `cb(delta)` for
every text chunk while still returning the assembled string at the end.
`AsyncSQLTranslator.translate(sql, stream_to=...)` forwards the callback
to each LLM call in the loop. Ollama deliberately falls back to
non-streaming on retries so the caller's UI buffer does not get
contaminated by deltas from a discarded prior attempt.

---

## Iteration events

The loop emits a typed event at every milestone. The contract is in
`src/sql2graph/engine/events.py`:

```python
# Pre-flight (input-side) events -- at most one fires, before generation:
@dataclass(frozen=True)
class ParseFailedEvent:         # the SQL did not parse
    message: str

@dataclass(frozen=True)
class UnmappedTablesEvent:      # SQL reads tables absent from the mapping
    tables: list[str]
    message: str

@dataclass(frozen=True)
class UnmappedColumnsEvent:     # SQL uses columns a mapped table omits
    columns: list[str]
    message: str

# Loop events:
@dataclass(frozen=True)
class GeneratedEvent:           # initial LLM call finished
    iteration: int              # always 1
    query: str

@dataclass(frozen=True)
class ValidatedEvent:           # one validate() call finished
    iteration: int
    query: str
    errors: list[str]
    passed: bool

@dataclass(frozen=True)
class FixGeneratedEvent:        # a fix LLM call finished
    iteration: int              # the iteration that just failed
    query: str                  # candidate for iteration N+1

@dataclass(frozen=True)
class StalledEvent:             # no-progress escalation (fresh-context retry)
    iteration: int
    query: str
    errors: list[str]

@dataclass(frozen=True)
class MaxIterationsReachedEvent:
    iteration: int
    errors: list[str]

@dataclass(frozen=True)
class CompletedEvent:           # always emitted last
    result: TranslationResult

TranslationEvent = (
    ParseFailedEvent | UnmappedTablesEvent | UnmappedColumnsEvent
    | GeneratedEvent | ValidatedEvent | FixGeneratedEvent
    | StalledEvent | MaxIterationsReachedEvent | CompletedEvent
)
EventHandler = Callable[[TranslationEvent], None]
```

Both `SQLTranslator.translate` and `AsyncSQLTranslator.translate` accept
an optional `on_event: EventHandler | None = None` parameter. Iteration
numbering matches the existing log lines exactly: `iteration=N` always
refers to validation pass N, so `FixGeneratedEvent.iteration=N` means
"the fix produced after iteration N failed; this candidate will be
validated as iteration N+1". This is the convention to internalise once
when consuming events.

**Handler exceptions are isolated.** Both translators wrap each handler
invocation in `_emit(handler, event)` (defined at the bottom of
`engine/translator.py` / `engine/async_translator.py`), which catches all exceptions,
logs them at WARNING, and returns. A misbehaving handler cannot abort a
user's translation. The trade-off is that handler bugs surface in logs
rather than as direct exceptions, acceptable for an observer pattern.

**Why typed events instead of subscribing to logger output?** The Streamlit
UI's earlier revision parsed library log strings ("Initial query
generated", "Validation passed on iteration N", etc.) to reconstruct
iteration progress for its timeline. That contract was brittle: a tweak
to a log format would silently break the UI's progress display. Typed
events make the contract explicit, statically checked, and trivially
testable with `events.append` as a handler.

The existing log lines stay emitted unchanged so any other code that
already depended on them continues to work; events are an additive
overlay.

---

## Prompt strategy

Three distinct prompts, built by separate functions in `engine/prompts.py`:

1. **System prompt** (`build_system_prompt`). Establishes the LLM's role,
   embeds the full schema mapping as structured text via
   `format_schema_context`, enumerates translation rules, and constrains
   output format ("ONLY valid query code, no markdown, no explanations").
2. **Generate prompt** (`build_generate_prompt`). Short user-turn:
   "Translate this SQL query: ...". The schema and rules already live in
   the system prompt; this turn carries only the per-call input.
3. **Fix prompt** (`build_fix_prompt`). Appended only after a validation
   failure. Contains the original SQL, the failing query, and the
   bulleted error list. Instructs the model to fix *only* those errors
   (without this constraint, low-temperature models tend to restructure
   the entire query on each retry).

### Why three prompts, not one

The system prompt should stay constant so the LLM has a stable "mental
model" of the schema; the fix prompt needs fresh per-iteration error
context. Keeping them separate prevents accidental context drift.
Conversation history accumulates: by the second fix iteration the
`messages` list contains `[sys, user, asst_1, fix_1, asst_2]`. The LLM
sees every prior attempt and every prior error in a single chat context.
If we built one giant prompt per call instead, we would lose that
accumulated context.

The three prompt builders are plain function calls that append to a
shared `messages` list, no graph nodes, no middleware, no separate
agents.

### Anthropic prompt caching

The Anthropic backends (both `AnthropicLLMClient` and
`AsyncAnthropicLLMClient`) emit the assembled system block with
`cache_control: {"type": "ephemeral"}` set. The schema + rules block is
identical across all iterations of a single translation, so iterations 2+
read it from Anthropic's prompt cache instead of paying for it as input
tokens. With a 1024-token minimum (2048 on Haiku) and a 5-minute TTL, a
3-iteration multi-iteration translation typically lands ~90% of its
system-prompt cost on cache reads.

Cache hit/write counts surface in the per-call `Anthropic call:` INFO log
line so consumers can observe cache effectiveness directly (see
`_log_anthropic_usage` in `src/sql2graph/llm/anthropic.py`). The
single-shot first call necessarily writes; every subsequent retry within
the TTL reads.

---

## Per-query prompt assembly

The system prompt is rebuilt for every translation, not cached once per
translator. The motivation is empirical: small models lose accuracy when
the system prompt contains rules irrelevant to the input. For example,
Cypher's 14-line `LIKE`/`ILIKE` mapping table on a query with no string
predicates is pure noise. The framework strips those rules out by
detecting which SQL operation clusters the input uses and emitting only
the corresponding rule chunks.

### The detector

`detect_features` (in `src/sql2graph/sql_features.py`) calls
`sqlglot.parse_one`, walks the resulting AST with `find_all`, and returns
a `frozenset[SqlFeature]` naming the clusters present. The enum has thirteen
members:

| `SqlFeature` | sqlglot nodes that light it up |
|---|---|
| `LIKE` | `exp.Like`, `exp.ILike` |
| `JOIN` | `exp.Join` |
| `AGGREGATION` | `exp.Group`, `exp.Having`, `exp.AggFunc` |
| `ORDER_LIMIT` | `exp.Order`, `exp.Limit`, `exp.Offset` |
| `CTE` | `exp.CTE` |
| `UNION` | `exp.Union`, `exp.Intersect`, `exp.Except` |
| `WINDOW` | `exp.Window` |
| `CASE` | `exp.Case` |
| `SUBQUERY` | `exp.Subquery`, `exp.Exists` (CTEs are excluded: they get their own bucket) |
| `DISTINCT` | `exp.Distinct` |
| `TEMPORAL` | an ISO-shaped date/timestamp `exp.Literal`, `exp.Cast` to a DATE/TIMESTAMP type, or `exp.CurrentDate`/`exp.CurrentTimestamp` (see `_has_temporal`) |
| `SCALAR` | a scalar string/number function (`UPPER`/`LOWER`/`LENGTH`/`SUBSTRING`/`TRIM`/`CONCAT`/`COALESCE`/`NULLIF`/`ROUND`/`ABS`/`\|\|`) or a non-temporal `exp.Cast` (see `_has_scalar`) |
| `NULL` | an `IS NULL` / `IS NOT NULL` predicate: an `exp.Is` carrying an `exp.Null` (see `_has_null_predicate`) |

On any `sqlglot.errors.ParseError` the function returns `ALL_FEATURES`,
which restores the pre-refactor "ship every rule" behaviour. That
fail-open is load-bearing: a silently-stripped rule would be a
translation-quality regression, while a few extra tokens on an
unparseable query is harmless.

### How the rules are gated

The feature set flows through two layers:

1. **Generic rules in `engine/prompts.py`.** `_GENERIC_FEATURE_RULES` (a small
   `dict[SqlFeature, str]` near the top of the module) holds the
   one-line, target-agnostic rules: currently `JOIN` and `AGGREGATION`.
   `build_system_prompt` iterates `SqlFeature` in declaration order and
   emits each line only if its feature is in the detected set.
2. **Target-specific rule chunks.**
   `TargetLanguage.system_prompt_section` now takes the feature set as
   an argument. `CypherTarget`, `AqlTarget`, and `GremlinTarget` each
   keep a private `_FEATURE_RULES: dict[SqlFeature, FeatureRule]` mapping
   (see `targets/cypher.py`, `targets/aql.py`, `targets/gremlin.py`)
   holding the per-operation rule chunks, and append only the chunks for
   features present, in `SqlFeature` declaration order. The mapping is
   **total** over `SqlFeature` for every target: each language defines a
   chunk for *every* feature, and a parametrized parity test
   (`test_target_feature_rules_cover_every_sql_feature`) fails the suite
   if any target drops one. This is deliberate: an earlier design let
   `system_prompt_section` look features up with `_FEATURE_RULES.get(...)`
   and *silently skip* a missing one, which made "deliberately not
   applicable" and "accidentally forgotten" indistinguishable. `TEMPORAL`
   shipped in `CypherTarget` alone for exactly that reason. Where a feature
   is a near no-op in a language, the chunk says so explicitly rather than
   being omitted (AQL/Gremlin `TEMPORAL` instruct the model to compare
   ISO-8601 strings directly and *not* to emit Cypher's `date(...)` /
   `datetime(...)` constructors).

   The shape of a target's section is fixed by the dataclasses in
   `targets/_rules.py`: a `BaseRules` always-on block with five named
   sections (output mandate → `Data model:` → `Core syntax:` →
   `These are NOT valid <lang>:` anti-patterns as `BAD -> GOOD` pairs →
   `Examples:`) rendered uniformly for all three targets, plus the
   `FeatureRule` chunks. The shared `compose_section` and `extract_query`
   helpers there replace logic the three targets previously duplicated
   verbatim. Worked examples render a shared set of SQL inputs
   (`EX_POINT_LOOKUP_SQL`, `EX_JOIN_FILTER_SQL`) so the base blocks are
   comparable across languages.

### Trade-off

The mechanism requires the AST detectors and the per-target rule chunks
to stay in sync. Adding a rule chunk without a matching detector means
the chunk never fires. Supporting a new operation cluster is now a
four-part change, all enforced by tests: a `SqlFeature` enum member, a
detector branch in `detect_features`, and a `FeatureRule` chunk in
**every** target's `_FEATURE_RULES` (the parity test rejects a partial
roll-out). For a feature with no meaningful work in some language, the
chunk states the no-op explicitly. Coverage stays total, so a genuine
"not applicable" reads differently from an accidental omission.

---

## Discriminated-union configs

Both model configs and server configs form Pydantic discriminated unions:

```python
ModelConfig  = Annotated[OllamaConfig | AnthropicConfig, Field(discriminator="provider")]
ServerConfig = Annotated[Neo4jConfig | ArangoDBConfig | GremlinConfig, Field(discriminator="type")]
```

A YAML file with `provider: "ollama"` deserialises to `OllamaConfig`; one
with `provider: "anthropic"` to `AnthropicConfig`. The loader functions
(`load_model_config`, `load_server_config`) return the precise subtype, so
the downstream factories (`make_llm`, `make_validator`) dispatch via a
single `isinstance` check, the same factory-by-tag pattern as the
original design, but with the tag validated by Pydantic at load time
rather than carried in a separate field of a larger config blob.

This pattern is what lets a caller load an arbitrary model-config path
without needing to know in advance whether the path points to an Ollama
or Anthropic config: it loads the file once, lets Pydantic pick the right
subclass, and the rest of the program is statically typed against the
union.

Both `AnthropicConfig` and `OllamaConfig` expose a `max_retries: int = 3`
field (validated `>= 0`). `AnthropicConfig` forwards it to the SDK's
built-in retry layer, which already does exponential backoff with jitter
on 408/409/429/5xx and connection errors. `OllamaConfig` is consumed by a
handwritten exponential-backoff loop inside
`OllamaLLMClient.chat()` / `AsyncOllamaLLMClient.chat()` (the `ollama`
SDK has no native retry) that retries on `RequestError` (connection
issues) and `ResponseError` with `status_code >= 500`, sleeping 1s, 2s,
4s, …. 4xx responses propagate immediately on the assumption that they
signal client-side mistakes a retry cannot fix (unknown model, malformed
request).

---

## Protocol-typed extension points

Three Protocols define the extension surface:

```python
class LLMClient(Protocol):
    def chat(self, messages: list[dict[str, Any]], *, temperature: float | None = None) -> ChatReply: ...
    def close(self) -> None: ...

class TargetLanguage(Protocol):
    @property
    def name(self) -> str: ...
    def system_prompt_section(self, features: frozenset[SqlFeature]) -> str: ...
    def extract_query(self, llm_response: str) -> str: ...
    def repair_hint(self, errors: list[str]) -> str | None: ...

class QueryValidator(Protocol):
    def validate(self, query: str) -> list[str]: ...
    def close(self) -> None: ...
```

### Why `Protocol`, not `ABC`?

* **Zero coupling.** Implementations do not need to `import` anything
  from `sql2graph`. A third-party Gremlin validator in a separate pip
  package can satisfy the protocol without touching `sql2graph`
  internals.
* **Duck-typed, mypy-verified.** `mypy --strict` checks that returned
  instances match the protocol shape.
* **No diamond-inheritance risk** if a future implementation needs to
  compose with another base class (caching adapter, metrics decorator).

An ABC would work but introduces a required import dependency for every
implementation.

---

## Why direct SDKs, not LangChain

* **Fewer dependencies.** `ollama` is a thin HTTP wrapper; `anthropic` is
  a focused Anthropic API client. LangChain pulls in hundreds of packages
  transitively.
* **The sync loop is easy to read and modify.** It is one screen of
  Python in `engine/translator.py` with no framework machinery hiding control
  flow. The async path (`engine/async_translator.py`) is a structural mirror,
  not a separate framework: `await` at the same call sites, same
  prompts, same events, same `TranslationResult`. The trade-off is two
  near-identical loop bodies; the upside is that neither path imports
  any orchestration layer.
* **No framework lock-in.** Adding a new provider is a ~30-line class
  against the `LLMClient` (or `AsyncLLMClient`) protocol, not a rewiring
  of a chain-of-runnables.
* **Easier to test.** Mocking `ollama.Client` or `anthropic.Anthropic` is
  trivial; mocking LangChain's full ecosystem is not. The
  `ScriptedLLM` / `ScriptedAsyncLLM` doubles in `tests/unit/_doubles.py` are
  a dozen lines each.

The trade-off: if the project grows to need tool calling, multi-agent
orchestration, or persistent checkpointing, a framework like LangGraph
would start paying for itself. Streaming and async are already covered
by the existing protocols, so those alone do not justify the framework
overhead.

---

## Known limitations

* **`TranslationState.target_language` is a `Literal["cypher", "aql", "gremlin"]`.**
  Adding a further target language requires widening this literal (and
  the analogous `Literal` in `TranslationResult`). The `TargetLanguage`
  Protocol itself is extensible; the literal is a separate, narrower
  declaration that exists to keep typed access to `state.target_language`
  precise through the loop. This is a deliberate trade-off between
  plugin-extensibility and end-to-end type precision.
* **`TargetLanguage.system_prompt_section()` is schema-blind.** It does
  not see the schema mapping. A future target requiring schema-aware
  prompt-section generation (for example, AQL prompts that enumerate
  vertex-collection names explicitly) would need to widen the Protocol
  to accept the schema as a parameter.
* **Sync and async translator bodies duplicate the loop.**
  `SQLTranslator.translate` and `AsyncSQLTranslator.translate` are kept
  structurally identical by hand. Logic that lives entirely *inside*
  either method (state transitions, event-emission ordering, iteration
  numbering) has no shared definition. The mitigations are (a) shared
  helpers for the interesting non-loop logic (Anthropic kwargs builder,
  usage logger, response extractor), and (b) explicit parity tests in
  `tests/unit/engine/` that drive both translators with the same
  scripted LLM double and assert identical event sequences. If a future change
  introduces a real algorithmic divergence between the two, this would
  be the place to factor a shared helper out, but trying to share the
  loop bodies themselves would force one path to compromise (probably
  the sync one: a sync function that wraps an async coroutine via
  `asyncio.run` is awkward and erases the sync path's "no event loop"
  property).
* **Streaming is async-only.** The `stream_to` callback is on
  `AsyncLLMClient.chat`, not `LLMClient.chat`. A sync streaming variant
  would block while consuming the stream, which defeats the point of
  streaming (live UI feedback); the sync path is for callers that just
  want a final string back.

---

## Generalising the pattern

The structural idea behind `sql2graph` is independent of both SQL and
graph databases: *generate an artifact with an LLM, validate it with a
deterministic compiler-like tool, then retry with the validator's errors
as additional context*. Any domain that pairs an LLM-generatable
artifact with a fast, programmatic validator fits the same shape: SQL
migrations checked by a planner, configuration files checked by a schema
validator, regex patterns checked against a sample corpus, infra
manifests checked by `terraform validate`, security rules checked by
their respective compilers.

What this project demonstrates is that the pattern does not require a
graph-orchestration runtime to express. The loop is a `while` block, the
state is one Pydantic model, the extension points are three Protocols,
and the per-query prompt is rebuilt from feature-gated chunks. A reader
adapting the pattern to a new domain mostly replaces the schema mapping,
the target language module, and the validator; the orchestrator stays
unchanged.
