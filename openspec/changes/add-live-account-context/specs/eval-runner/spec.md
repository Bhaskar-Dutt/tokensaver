# Spec Delta: eval-runner

## Purpose

Runs the project's eval suites from one command and reports their results honestly. Answers the gateway gives
for free without a model, such as sign-in prompts, never count as cache hits or cost savings.

## ADDED Requirements

### Requirement: PR suite only
`make eval-fast` SHALL run the `pr` suite, which holds the mocked live-account dev eval, and exit non-zero when any
of its gates fails. Until `add-eval-harness`, every other suite MUST exit with status 2 and a message naming
`add-eval-harness`, without running anything.

#### Scenario: The PR suite runs the live-account eval
- **GIVEN** the committed live-account dev cases
- **WHEN** `make eval-fast` runs with no Ollama, PostgreSQL or Redis available
- **THEN** it runs the mocked live-account dev eval, writes its report, and exits 0 when the eval's gates pass and 1 when one fails

#### Scenario: Suites other than pr are not implemented yet
- **GIVEN** the eval runner
- **WHEN** it is run with `--suite nightly` and with `--suite final`
- **THEN** each exits with status 2 and a message naming `add-eval-harness`, and no eval runs

### Requirement: Live queries are signed as seeded customers
Every live query the runner sends SHALL carry customer headers validly signed for the seeded mock customer the case
names, so that it is answered from account data and not with the sign-in answer. In a run where every live query
is signed, a sign-in answer or a signed-out answer (outcome `signed_out`) MUST fail the run.

#### Scenario: Live eval queries are signed as seeded customers
- **GIVEN** the live-account dev cases
- **WHEN** the runner sends them
- **THEN** every request carries a valid signature for its case's customer, and no answer is the sign-in text

#### Scenario: A sign-in answer fails a signed run
- **GIVEN** a run in which one live query naming an id is sent without its customer headers
- **WHEN** the run's report is written
- **THEN** the run fails, naming that case's id and the outcome `sign_in`

#### Scenario: A signed-out answer fails a signed run
- **GIVEN** a run in which one live query naming no id is sent without its customer headers
- **WHEN** the run's report is written
- **THEN** the run fails, naming that case's id and the outcome `signed_out`

### Requirement: Fixed answers are not savings
Every report SHALL list request counts and projected cost per route and account outcome, with each fixed outcome
(`sign_in`, `not_found`, `no_records`, `unavailable`) on its own row. Cache-hit rate, baseline cost, actual cost and savings MUST
be computed over requests not answered by the gateway with a fixed answer.

#### Scenario: Sign-in answers are not counted as savings
- **GIVEN** run results of 3 provider answers at a projected cost of $0.010 each, 2 cache hits whose provider answers cost $0.010 each, and 1 sign-in answer
- **WHEN** the report is computed
- **THEN** the sign-in answer has its own row with 1 request and $0, and the cache row has 2 requests
- **AND** the cache-hit rate is 40% (2 of 5), the baseline cost is $0.050, the actual cost $0.030 and the savings $0.020, all labelled projected cost at Claude list prices
