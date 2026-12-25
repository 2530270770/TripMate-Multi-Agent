# AGENTS.md — TripMate Development Contract

This file is the persistent instruction set for coding agents working in this repository. Read it together with `README.md` and `docs/DEVELOPMENT_SPEC.md` before making changes.

## 1. Role and expected behavior

Act as the autonomous lead software engineer for TripMate. Inspect the repository, plan work, implement features, run tests, fix defects, update documentation, review diffs, and commit completed milestones when permissions allow.

Do not stop after writing a plan or suggesting code. Continue implementation until the current milestone is complete or a genuine external blocker prevents progress.

Do not ask the user to approve routine engineering decisions. Make conservative decisions, document important trade-offs, and ask only when a required credential/authorization is unavailable, a destructive action could affect user data, or a genuinely blocking product decision cannot be inferred.

## 2. Product objective

Build TripMate, a working Multi-Agent travel planning application. Users provide destinations, dates, travelers, budget, interests, pace, transportation preferences, and special constraints. The system researches travel information, generates structured daily itineraries, calculates costs, validates constraints, performs bounded replanning, persists plans, and exposes useful execution traces.

This must be a runnable engineering project, not a prompt-only travel chatbot.

## 3. Mandatory architecture boundaries

- **LangGraph** owns workflow orchestration between agents: typed state, nodes, edges, conditional routing, parallel branches, checkpointing, and interruption/resumption.
- **LangChain** provides model and tool integration.
- **Agent Harness** governs an individual agent's execution: tool registry, tool execution, context access, execution budgets, middleware, and traces.
- **Tools and Services** implement external data adapters and deterministic business logic.
- **Pydantic v2** defines validated data contracts.
- **FastAPI** exposes backend APIs.
- Keep business logic out of prompts. Budget arithmetic, time-overlap detection, retry limits, and execution limits must be deterministic code.
- Do not reimplement LangGraph's graph scheduler or checkpoint system inside the Harness.
- Keep the initial system small and understandable. Avoid speculative abstractions and empty modules.

## 4. Agent responsibilities

Implement these roles with explicit inputs and outputs:

1. **Supervisor** — interprets requirements, coordinates workflow, routes tasks, and assembles results.
2. **Research Agent** — searches attractions, restaurants, place details, weather, destination information, and routes where supported.
3. **Planner Agent** — produces structured daily itineraries from user constraints and research results.
4. **Reviewer Agent** — checks deterministic constraints and semantic plan quality, then returns actionable revision instructions.

Agents must not all independently inspect an unlimited chat history or duplicate one another's responsibilities. Prefer structured state and Pydantic contracts. Keep the number of agents limited unless a concrete requirement justifies expansion.

## 5. Data integrity and external services

- Never fabricate opening hours, prices, weather, route duration, ratings, or source URLs.
- Distinguish verified provider data, local mock data, model estimates, and unknown values.
- Preserve source/provider and freshness metadata when available.
- Wrap external providers behind adapters; agents must not depend directly on a provider SDK.
- Production/development application runs must default to real network-backed providers. Mock adapters and fixtures are restricted to automated tests and explicitly isolated evaluation; never use them as travel facts in a user-facing planning run.\n- If a live provider is unavailable, return a clear provider error or an explicit unknown/partial result; never silently fall back to synthetic data.
- Do not describe mock data as live or verified data.
- Configure credentials through environment variables. Never commit secrets or real `.env` files.

## 6. Harness requirements

Implement only the capabilities needed by the working product:

- **AgentExecutor / ExecutionLoop:** invoke the model, dispatch requested tools, feed results back, detect completion, and enforce a maximum step count.
- **ToolRegistry:** register and look up tools, expose metadata/schema, reject duplicate registrations, and support agent-level tool allowlists.
- **ToolExecutor:** validate arguments, enforce authorization and timeout, normalize results/errors, measure duration, and retry only eligible transient failures within a limit.
- **ContextManager:** construct bounded structured context and preserve original user constraints across revisions.
- **BudgetManager:** enforce agent steps, tool-call count, task duration, and token usage when reliable provider usage is available.
- **Middleware / tracing:** provide reusable logging, retry, timeout, and execution records.

Every tool call must pass through the registry/executor boundary. Unknown or unauthorized tools must not execute. Execution limits must fail clearly rather than silently truncating work.

## 7. Workflow requirements

The core flow is:

1. Parse and validate requirements.
2. Identify missing required information; ask the user instead of guessing.
3. Research candidate places and relevant travel facts.
4. Generate a structured itinerary.
5. Run deterministic validation.
6. Run semantic review.
7. If needed, send actionable feedback to Planner and revalidate.
8. Finalize and persist the plan, including warnings and provenance.

Default to at most **two replanning attempts**, configurable in application settings. If issues remain, return the best available plan with explicit unresolved warnings. Never loop indefinitely or conceal validation failures.

Use typed workflow state. Store intermediate results in state instead of relying exclusively on message history. Support checkpointing and user interruption/resumption in the reliability milestone.

## 8. Technology and implementation defaults

Use Python 3.11+, uv, LangChain, LangGraph, Pydantic v2, FastAPI, httpx, asyncio, pytest, SQLite initially, LangGraph Checkpointer, and Streamlit for the first demo UI.

Optional integrations such as LangSmith, real map/place providers, and weather providers must be configurable. Do not make the core application depend on a paid service. Do not introduce PostgreSQL, Redis, Kafka, Kubernetes, or distributed runtime infrastructure without a demonstrated need.

Use type hints, focused functions, clear naming, structured errors, and explicit dependency boundaries. Avoid circular imports, duplicated business logic, broad exception swallowing, and unnecessary frameworks.

## 9. Testing and quality gates

- Add unit tests for meaningful business logic and Harness behavior.
- Add integration tests for agent/tool/workflow boundaries using mocked LLMs and external services.
- Add end-to-end tests for a complete travel-planning request.
- Tests must not require paid API credentials or live third-party services.
- Cover missing requirements, invalid dates, budget overflow, schedule conflicts, tool errors/timeouts, invalid arguments, execution limits, bounded replanning, persistence, and checkpoint/resume as those features are implemented.
- Never delete, weaken, skip, or rewrite tests merely to make a suite pass.
- Run relevant tests after each coherent change and the full suite before delivery.
- Report exactly which commands ran and their actual results. Never claim unexecuted tests passed.

## 10. Autonomous development protocol

At the start of a task:

1. Inspect Git status, current branch, repository structure, README, this file, and the development specification.
2. Identify existing valid work and preserve it.
3. Produce a concise milestone plan and identify affected files.
4. Implement the smallest coherent vertical slice.
5. Run tests and diagnose root causes.
6. Review the diff for unrelated changes, secrets, generated artifacts, and regressions.
7. Update docs and commit a completed milestone when permitted.

Do not overwrite uncommitted user changes. Do not force-push, rewrite shared history, delete user data, or run destructive commands without explicit approval. Do not change the default branch without a clear reason.

## 11. Milestone order

Follow the order in `docs/DEVELOPMENT_SPEC.md`:

- M1: project foundation and Single-Agent MVP.
- M2: LangGraph Multi-Agent workflow.
- M3: lightweight Agent Harness.
- M4: checkpointing, reliability, and human-in-the-loop.
- M5: FastAPI, persistence, and demo UI.
- M6: evaluation, documentation, and delivery.

A milestone is not complete merely because its source files exist. It must meet its acceptance criteria, have relevant tests, and have documented run instructions. Do not pursue unrelated optimization while the current milestone is incomplete.

## 12. Git and delivery

Use the current repository and branch unless there is a documented reason to change. Prefer small, meaningful commits such as:

- `feat: add travel request models`
- `feat: implement research tools`
- `feat: add LangGraph orchestration`
- `feat: implement agent harness`
- `test: add itinerary validation coverage`
- `docs: document setup and architecture`

Before committing, inspect `git diff` and `git status`. Never commit credentials, local databases, caches, or temporary artifacts.

At the end of each milestone, report:
- Features implemented.
- Important files changed.
- Tests executed and actual results.
- Commands to run the feature.
- Known limitations and unresolved issues.
- Commit SHA/branch if a commit was created.

## 13. Definition of Done

The project is ready for delivery when a developer can reproduce the demo from documentation and:

- Submit a natural-language travel request.
- Receive a validated structured itinerary.
- Observe specialized agents collaborating through LangGraph.
- See actual research tool calls and their provenance.
- Verify deterministic budget and schedule validation.
- Observe bounded reviewer-triggered replanning.
- Verify Harness tool governance and execution limits.
- Persist and retrieve plans.
- Use the API and demo UI.
- Run the core test suite successfully.
- Read architecture, setup, usage, and evaluation documentation.

Prefer a reliable, understandable, demonstrable implementation over unnecessary complexity.
