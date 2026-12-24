# TripMate Development Specification

> Version: 1.0  
> Status: Engineering target / implementation specification  
> Companion instructions: repository-root `AGENTS.md`

## 1. Product overview

TripMate is a Multi-Agent travel planning application built with LangChain, LangGraph, Pydantic, FastAPI, and a lightweight custom Agent Harness.

It accepts natural-language travel requirements and produces structured, constraint-aware daily itineraries. It is intended to demonstrate practical Agent application engineering: tool use, specialized agents, workflow orchestration, execution governance, deterministic validation, bounded replanning, persistence, observability, and evaluation.

It is not intended to be a booking or payment platform.

### 1.1 Example user request

A user might request:

- Destination: Osaka and Kyoto, Japan.
- Dates: five days.
- Travelers: two.
- Budget: CNY 8,000 per person.
- Interests: anime, local food, nature, and history.
- Pace: relaxed, around three or four major activities per day.
- Constraints: minimize backtracking, include local food, account for transport/food/tickets, and do not present unverified opening hours as facts.

The system should parse the request, research candidate places, construct a day-by-day plan, estimate costs, validate constraints, revise the plan when possible, and disclose unresolved uncertainty.

### 1.2 Product principles

1. **LLM for language and semantic reasoning:** requirement interpretation, candidate selection, itinerary composition, and qualitative review.
2. **Code for deterministic truth:** arithmetic, date validation, time-overlap checks, execution limits, and persistence.
3. **Evidence-aware output:** retain data sources and distinguish provider facts, mock data, estimates, and unknowns.
4. **Bounded autonomy:** every agent loop, tool retry, and replanning path has an explicit limit.
5. **Small vertical slices:** establish a working end-to-end path before expanding architecture.
6. **Observable behavior:** agent decisions, tool calls, durations, errors, and review outcomes should be inspectable.

## 2. Scope

### 2.1 In scope

- Natural-language travel requirement parsing.
- Structured Pydantic data contracts.
- Attraction and restaurant research.
- Place detail, destination information, weather, and route adapters where provider support exists.
- Single-Agent tool-calling MVP.
- Supervisor, Research, Planner, and Reviewer roles.
- LangGraph stateful workflow and conditional routing.
- Deterministic schedule and budget validation.
- Bounded replanning.
- Lightweight Agent Harness.
- Checkpointing and user confirmation/modification.
- FastAPI backend and Streamlit demonstration UI.
- Persistence of travel plans and workflow state.
- Tests, evaluation dataset, and reports.
- Docker-based local startup if it simplifies reproducibility.

### 2.2 Explicitly out of scope for the first version

- Booking flights, hotels, tickets, or restaurants.
- Payment processing or handling financial credentials.
- A distributed Agent Runtime.
- Kubernetes, Kafka, or Redis infrastructure without a demonstrated need.
- A custom code execution sandbox.
- Training or hosting foundation models.
- Complex autonomous web browsing where a stable API adapter is sufficient.
- A production-grade global travel inventory.

## 3. Architecture and responsibility boundaries

The system has five logical layers.

### 3.1 API and presentation

Responsibilities:
- Accept travel requests.
- Retrieve plans and execution status.
- Accept user edits and confirmations.
- Stream progress events when implemented.
- Present daily itinerary, costs, warnings, and sources.

Recommended components: FastAPI and Streamlit for the initial delivery.

### 3.2 Multi-Agent orchestration

LangGraph owns cross-agent workflow control:
- Shared typed state.
- Nodes and edges.
- Conditional routing.
- Parallel research branches where useful.
- Retry/replanning routing.
- Checkpointing and interruption/resumption.

It must not contain provider-specific API implementation or duplicate business calculations.

### 3.3 Agent roles

| Agent | Responsibilities | Input | Output |
|---|---|---|---|
| Supervisor | Parse/coordinate, route work, summarize | User request and workflow state | Validated requirements and routing decisions |
| Research | Gather candidate travel facts | Requirements and research tasks | Evidence-bearing candidate places and facts |
| Planner | Compose daily schedule | Requirements and research results | Structured TravelPlan |
| Reviewer | Evaluate constraints and quality | Plan, constraints, validation results | ReviewResult and actionable feedback |

The first release should not add agents merely to increase the count. Add another role only when its responsibility and interface are distinct.

### 3.4 Agent Harness

The Harness governs one agent's execution:
- AgentExecutor and ExecutionLoop.
- ToolRegistry and ToolExecutor.
- ContextManager.
- BudgetManager.
- Middleware and execution tracing.

It does not own the multi-agent graph, graph checkpointing, or business workflow routing.

### 3.5 Tools, services, and persistence

- Tools expose narrow capabilities to agents.
- Services implement deterministic business logic and provider adapters.
- Repositories persist plans and related application data.
- LangGraph checkpointer persists resumable graph state.
- Observability records executions and metrics.

## 4. Core data contracts

Use Pydantic v2. The following are conceptual contracts; implementation may refine field names while preserving semantics.

### 4.1 TravelRequest

Required concepts:
- `origin`: optional departure location.
- `destinations`: one or more destination cities/regions.
- `start_date` and `end_date`.
- `travelers`: positive integer.
- `total_budget`: positive numeric amount.
- `currency`: ISO-like currency code, default CNY.
- `budget_basis`: per-person or whole-group; must be explicit to avoid ambiguity.
- `interests`: list of user interests.
- `travel_pace`: relaxed, moderate, or intensive.
- `transport_preferences`: optional list.
- `accommodation_preferences`: optional list.
- `requirements`: additional constraints.

Validation:
- End date must not precede start date.
- Travelers must be greater than zero.
- Budget must be positive.
- Missing critical values must be requested from the user, not guessed.
- Normalize dates and currency consistently.

### 4.2 Place

Suggested fields:
- `place_id`, `name`, `city`, `category`.
- `address`, `latitude`, `longitude`.
- `description`, `tags`.
- `estimated_visit_duration_minutes`.
- `estimated_cost` and `currency`.
- `opening_hours` or structured opening-hours representation when available.
- `rating` only when supplied by a source.
- `source_name`, `source_url`, `retrieved_at`.
- `data_origin`: provider, mock, model_estimate, or unknown.
- `confidence` only where its meaning is defined.

Unknown facts must remain null/unknown. Do not invent coordinates, prices, opening hours, or ratings.

### 4.3 ItineraryItem

Suggested fields:
- `date`, `place`.
- `start_time`, `end_time`.
- `activity_description`.
- `estimated_cost` and `currency`.
- `transport_from_previous`.
- `travel_duration_from_previous_minutes`.
- `source_refs` and `warnings`.

### 4.4 DailyItinerary and TravelPlan

DailyItinerary:
- Date and city/area.
- Ordered activity list.
- Daily cost estimate.
- Notes and warnings.

TravelPlan:
- Request snapshot.
- Ordered daily itineraries.
- Cost breakdown by category.
- Total estimated cost and remaining budget.
- Currency and budget basis.
- Review status, issues, and warnings.
- Research provenance.
- Plan version and timestamps.

### 4.5 ReviewResult

A review issue should include:
- Severity: error, warning, or info.
- Category: schedule, budget, route, preference, data_quality, or other.
- Description.
- Affected date/item when known.
- Actionable suggested fix.

ReviewResult should include pass/fail, issue list, summary, and reviewer metadata.

### 4.6 Execution records

Record:
- Run/session ID.
- Agent and tool names.
- Start/end timestamps and duration.
- Status.
- Step and tool-call counts.
- Token usage where available.
- Error category and safe error summary.
- Relevant input/output references or redacted summaries.

Do not log secrets or unnecessarily store sensitive user content.

## 5. Research tools and provider adapters

### 5.1 Tool contracts

Implement tools behind stable interfaces:

| Tool | Purpose | Required inputs |
|---|---|---|
| `search_attractions` | Find candidate attractions | Destination, interest/query, optional filters |
| `search_restaurants` | Find candidate restaurants | Destination, cuisine/preferences, optional budget |
| `get_place_details` | Retrieve details for a known place | Provider/place identifier |
| `get_weather` | Retrieve forecast or historical/current weather where supported | Location and date/range |
| `search_route` | Estimate travel route | Origin, destination, travel mode |
| `search_destination_info` | Retrieve supplementary destination information | Destination and query |

Each tool must define validated inputs, typed output, timeout, error semantics, and source metadata.

### 5.2 Adapter design

Agents call tool interfaces, not provider SDKs directly. Provider adapters translate provider responses into internal Place/Route/Weather models.

A mock adapter must implement the same interface as the real adapter. Configuration selects the provider. Tests should use deterministic fixtures.

### 5.3 Data provenance

Every fact should be classified where practical:
- Provider-sourced fact.
- Mock fixture.
- Model-generated estimate.
- Unknown/unavailable.

The UI and final response must not present model estimates or mock fixtures as verified live facts.

### 5.4 Provider selection

Choose providers only after checking:
- API availability and geographic coverage.
- Authentication and secret handling.
- Rate limits and pricing.
- Terms of use and attribution requirements.
- Ability to return stable identifiers and source metadata.
- Testability and mockability.

Do not block M1 on real provider credentials.

## 6. Planner behavior

Planner receives the validated TravelRequest and Research results. It returns a Pydantic TravelPlan.

It should:
1. Allocate candidate places across travel dates.
2. Group activities geographically to reduce unnecessary backtracking.
3. Respect opening-hour evidence when available.
4. Account for estimated visit duration and route duration when available.
5. Balance user interests and requested pace.
6. Produce realistic time slots with reasonable breaks.
7. Estimate costs and label uncertain values.
8. Avoid using a place when critical information is missing unless it explicitly warns the user.
9. Preserve references to the research evidence used.

The LLM proposes the itinerary; deterministic services recompute totals and validate schedule constraints before the plan is accepted.

## 7. Reviewer and deterministic validation

Use two complementary review layers.

### 7.1 Deterministic validators

Implement pure, independently testable functions for:

- Date range: every activity belongs to the trip.
- Time validity: end time is after start time.
- Overlap: activities on the same date do not overlap.
- Duration: activity duration is positive and plausible under configured rules.
- Budget: recompute item/category/total costs and compare with the correct budget basis.
- Required fields: verify critical location/time fields.
- Daily load: compare activity count and schedule density with requested pace.
- Route feasibility: flag implausible transitions when route data is available.

Do not treat missing provider data as proof that an activity is impossible. Return a warning or unknown status where appropriate.

### 7.2 Semantic LLM review

Evaluate:
- Interest and preference coverage.
- Whether the pace feels too rushed.
- Whether the daily grouping is sensible.
- Whether the plan follows special user constraints.
- Whether the plan has a coherent travel narrative.

The semantic reviewer must return structured ReviewResult, not unstructured approval text.

### 7.3 Replanning policy

Default maximum: two replanning attempts, configurable.

For each attempt:
1. Collect deterministic and semantic review issues.
2. Convert issues into concise revision instructions.
3. Provide Planner with the current plan, original request, and feedback.
4. Generate a new plan.
5. Recompute deterministic checks.
6. Run review again.

If the retry limit is reached, return the best available plan with unresolved issues clearly exposed. Never silently mark a failed plan as passed.

## 8. LangGraph workflow specification

### 8.1 Logical flow

`START → parse_requirements → completeness_check`

If required information is missing, interrupt/request clarification. Otherwise:

`research → plan → deterministic_validate → semantic_review`

Then:
- Passed: `finalize → persist → END`.
- Failed and retry budget remains: `revision_feedback → plan`.
- Failed and no retry remains: `finalize_with_warnings → persist → END`.

### 8.2 State

State should contain typed or validated representations of:
- Session/thread ID.
- Original user request.
- Parsed TravelRequest.
- Missing fields/clarification status.
- Research tasks and results.
- Current TravelPlan.
- Deterministic validation result.
- Semantic ReviewResult.
- Replanning counter.
- Execution status and warnings.
- Final response/reference.

Avoid storing large duplicated message histories when structured outputs suffice. Store references or compact summaries for large tool payloads.

### 8.3 Parallel research

Independent attraction, restaurant, and weather searches may run concurrently. Each branch must have:
- Its own timeout and error handling.
- A typed result.
- A clear partial-failure policy.
- A deterministic merge step.

Do not parallelize dependent tasks or allow concurrent branches to overwrite unrelated state fields.

### 8.4 Checkpoint and human-in-the-loop

Use LangGraph's supported checkpointer and interrupt/resume mechanisms. Persist stable thread identifiers. A user edit should be validated and merged into the request state before continuing. Do not implement a second custom graph checkpoint engine.

## 9. Agent Harness specification

### 9.1 AgentExecutor

Public entry point for executing an agent task. It receives:
- Agent/model configuration.
- Task input.
- Structured context.
- Allowed tools.
- Execution policy/budget.
- Trace/run identifier.

It returns a typed result and execution record.

### 9.2 ExecutionLoop

Responsibilities:
1. Build model input from bounded context.
2. Invoke the model.
3. Detect final response or tool calls.
4. Enforce step and tool-call budgets.
5. Dispatch tool calls through ToolExecutor.
6. Append normalized tool results.
7. Continue until final response or a defined stop condition.
8. Validate structured output where required.

Prefer LangChain's supported tool-calling interfaces where they satisfy the requirement. The custom loop should add governance, not recreate model protocol handling unnecessarily.

### 9.3 ToolRegistry

Store tool name, description, input schema, callable, owner/allowlist metadata, and availability. Reject duplicate names unless an explicit replacement policy exists. Unknown tools must produce a typed error.

### 9.4 ToolExecutor

Execution sequence:
1. Resolve tool in registry.
2. Check calling agent is allowed to use it.
3. Validate arguments.
4. Check remaining call budget.
5. Execute with timeout.
6. Normalize success/error result.
7. Record duration and status.
8. Retry only transient errors according to policy.

Never retry validation failures, permission failures, or other known permanent errors.

### 9.5 ContextManager

Keep separate structured sections for:
- Original user constraints.
- Current task.
- Research evidence.
- Current plan.
- Reviewer feedback.
- Recent execution summary.

When a plan is revised, original hard constraints must remain available. Context truncation must not silently remove budget, dates, traveler count, or special constraints.

### 9.6 BudgetManager

At minimum enforce:
- Maximum model/agent steps.
- Maximum tool calls.
- Maximum task duration.
- Maximum replanning attempts.

Accumulate token usage only when provider responses expose reliable usage metadata. If usage is unavailable, do not invent it; rely on step/time limits.

### 9.7 Middleware and observability

Provide reusable hooks for before/after agent and tool execution, error handling, timeout, retry, and logging. Use structured logs with run IDs and duration. Redact secrets and avoid logging full sensitive payloads by default.

## 10. Services and deterministic business logic

Implement service functions independently from LLMs:

- Budget aggregation and currency/budget-basis handling.
- Schedule validation.
- Route feasibility checks when route data exists.
- Itinerary normalization and final validation.
- Plan versioning and update logic.

All calculations must be reproducible and covered by unit tests. Currency conversion, if added, must identify its exchange-rate source and timestamp; do not silently combine currencies.

## 11. Persistence

Start with SQLite unless repository constraints suggest otherwise.

Persist at least:
- Travel request snapshot.
- Plan and plan versions.
- Created/updated timestamps.
- Status and warnings.
- Stable identifiers for retrieval.

Use repository abstractions only where they make persistence testable or replaceable. LangGraph checkpoint storage is a separate responsibility from application plan storage; avoid conflating them.

## 12. API contract

Initial target endpoints:

| Method | Path | Purpose |
|---|---|---|
| POST | `/api/trips` | Create a planning request |
| GET | `/api/trips/{trip_id}` | Retrieve plan and status |
| PATCH | `/api/trips/{trip_id}` | Update constraints or request replanning |
| POST | `/api/trips/{trip_id}/resume` | Resume an interrupted workflow |
| GET | `/api/trips/{trip_id}/events` | Stream progress events (SSE) |

Use typed request/response schemas, appropriate status codes, and consistent error payloads. Do not expose secrets or raw provider exceptions to clients.

## 13. Frontend requirements

Use Streamlit for the first demonstrable UI unless there is a strong repository-specific reason not to.

Required screens/components:
- Travel request form.
- Planning progress and agent status.
- Daily itinerary grouped by date.
- Place details and source/provenance labels.
- Cost breakdown and remaining budget.
- Validation warnings and reviewer feedback.
- Edit/replan interaction.
- Execution trace summary.

Keep visual design simple. Correctness, clarity, and reproducibility take priority.

## 14. Testing strategy

### 14.1 Unit tests

Cover:
- Pydantic validation.
- Budget calculations and budget basis.
- Date/time validation and overlaps.
- ToolRegistry registration/lookup/permissions.
- ToolExecutor argument validation, timeout, errors, retries.
- BudgetManager limits.
- ContextManager preservation of original constraints.
- Provider adapter normalization.

### 14.2 Integration tests

Cover:
- Research tools return normalized, sourced data.
- Planner consumes research results and emits valid TravelPlan.
- Reviewer identifies known test defects.
- Graph conditional routing and bounded replanning.
- Parallel research partial failures.
- Persistence and retrieval.
- Checkpoint and resume.
- API request and error handling.

Use fake LLMs and deterministic provider fixtures. Tests must run without paid API credentials.

### 14.3 End-to-end tests

At least one complete request should flow from input to structured plan, validation, persistence, and retrieval. Include at least one scenario where Reviewer feedback triggers replanning and one where the retry limit is reached.

## 15. Evaluation

Create a versioned dataset of representative travel requests. Include:
- Standard single-city trip.
- Multi-city trip.
- Tight budget.
- Missing required fields.
- Dense schedule / time conflicts.
- Conflicting user constraints.
- Provider timeout/failure.
- Reviewer-triggered replanning.
- User edit after an initial plan.

Measure:
- Task Completion Rate.
- Constraint Satisfaction Rate.
- Budget Violation Rate.
- Schedule Conflict Rate.
- Tool Success Rate.
- Replanning Success Rate.
- Average Execution Steps.
- Average Latency.

Compute deterministic metrics with code. Semantic quality may use documented human review or LLM-as-a-Judge, but record the rubric and distinguish it from objective validation. Save JSON results and a Markdown summary under `eval/reports/`.

## 16. Milestones and acceptance criteria

### M1 — Foundation and Single-Agent MVP

Implementation:
- Initialize project and dependency management.
- Add configuration and LLM factory.
- Define core Pydantic models.
- Add mock attraction/restaurant tools.
- Implement one tool-calling travel agent.
- Generate a structured TravelPlan.
- Add unit and end-to-end tests.

Acceptance:
- A user request can run end-to-end locally.
- Tool calls actually execute.
- Output validates against Pydantic models.
- Mock mode works without API keys.
- Setup and run commands are documented.

### M2 — Multi-Agent and LangGraph

Implementation:
- Add typed graph state.
- Add Supervisor, Research, Planner, Reviewer nodes/agents.
- Add conditional routing.
- Add parallel independent research tasks.
- Add deterministic validation and semantic review.
- Add bounded replanning.

Acceptance:
- Each agent has a distinct responsibility and typed outputs.
- The graph reaches a final state.
- A known invalid plan triggers revision.
- Replanning never exceeds configured maximum.
- Graph routing is covered by tests.

### M3 — Harness Core

Implementation:
- AgentExecutor and ExecutionLoop.
- ToolRegistry and ToolExecutor.
- ContextManager.
- BudgetManager.
- Timeout/retry/logging middleware.
- Execution records.

Acceptance:
- Agent tool calls are governed by the Harness.
- Unknown/disallowed tools cannot execute.
- Invalid arguments fail clearly.
- Step, call, and time limits work.
- Tool execution results and errors are observable.

### M4 — Reliability and HITL

Implementation:
- Checkpointer integration.
- Interrupt for missing information or user confirmation.
- Resume with stable thread ID.
- User edits and constraint preservation.
- Failure recovery and retry classification.

Acceptance:
- A paused workflow can resume.
- User changes are validated.
- Original hard constraints are not accidentally lost.
- Failure states are recoverable or clearly reported.

### M5 — API, persistence, and UI

Implementation:
- FastAPI endpoints.
- SQLite repositories.
- Plan retrieval and update.
- Streamlit UI.
- Progress events/SSE where practical.
- Docker Compose if useful for reproducible startup.

Acceptance:
- User can submit, view, edit, and regenerate a plan through the interface.
- Plan persists across application restart.
- API documentation is available.
- A clean local startup is documented.

### M6 — Evaluation and delivery

Implementation:
- Full test coverage of critical paths.
- Evaluation dataset and runner.
- Machine-readable results and Markdown report.
- Architecture/setup/API documentation.
- README and demo instructions.
- Final regression run.

Acceptance:
- A new developer can reproduce the demo.
- Tests run using documented commands.
- Evaluation results are reproducible and accurately labeled.
- Known limitations are documented.
- No secrets or unintended generated files are committed.

## 17. Suggested repository structure

Create directories incrementally as implementation requires them. Do not create empty placeholder modules just to match this tree.

```text
TripMate-Multi-Agent/
├── app/
│   ├── main.py
│   ├── core/                 # config, logging, exceptions
│   ├── api/                  # FastAPI routes and schemas
│   ├── models/               # Pydantic contracts
│   ├── llm/                  # provider configuration and factory
│   ├── agents/               # supervisor, research, planner, reviewer
│   ├── orchestration/        # LangGraph state, nodes, graph, routing
│   ├── harness/              # execution loop, registry, executor, context, budget
│   ├── tools/                # agent-callable tools
│   ├── services/             # provider adapters and deterministic logic
│   ├── storage/              # database and repositories
│   └── observability/        # tracing, events, metrics
├── frontend/
├── tests/
│   ├── unit/
│   ├── integration/
│   └── e2e/
├── eval/
│   ├── datasets/
│   └── reports/
├── docs/
├── scripts/
├── .env.example
├── .gitignore
├── pyproject.toml
├── Dockerfile
├── docker-compose.yml
├── AGENTS.md
└── README.md
```

## 18. Suggested configuration

Centralize settings. Exact names may vary, but support equivalents of:

- Application environment and log level.
- LLM provider, model, API base, and secret reference.
- Tool provider selection (mock/real).
- Provider API keys through environment variables.
- Per-tool timeout and retry count.
- Agent maximum steps.
- Maximum tool calls per task.
- Maximum task duration.
- Maximum replanning attempts.
- Database URL/path.
- LangSmith tracing enablement and project name (optional).

Provide `.env.example` with placeholders only. Never commit a real `.env`.

## 19. Git and delivery conventions

Use the existing default branch and preserve user changes. Do not force-push or rewrite shared history.

Prefer focused commits:
- `feat: add travel request models`
- `feat: implement research tools`
- `feat: add LangGraph orchestration`
- `feat: implement agent harness`
- `test: add itinerary validation coverage`
- `docs: add evaluation report`

Before every commit, inspect status and diff. At delivery, report implemented features, changed files, actual test commands/results, startup instructions, known limitations, branch, and commit SHA.

## 20. Final Definition of Done

TripMate is deliverable when:
- A user can submit a natural-language travel request.
- The system parses and validates requirements without guessing missing critical facts.
- Research tools are actually invoked and preserve provenance.
- Specialized agents collaborate through LangGraph.
- Planner returns a structured itinerary.
- Deterministic code validates dates, times, and budget.
- Reviewer feedback can trigger bounded replanning.
- Harness governs tool access, execution steps, calls, and timeouts.
- Plans can be persisted and retrieved.
- The API and demo UI are runnable.
- Critical tests pass.
- Evaluation and documentation are reproducible.
- A new developer can follow the docs to launch the demo.

The priority is a reliable, explainable, maintainable engineering project—not maximum feature count.
