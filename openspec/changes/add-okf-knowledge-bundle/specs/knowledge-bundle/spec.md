# Spec Delta: knowledge-bundle

## Purpose

The support knowledge base in `knowledge/`, an OKF 0.3 bundle written from the Bitext answers, and the rules every
later change uses to read it: which concepts may be used, how a retired concept leads to its replacement, and
when a concept's content has changed.

## ADDED Requirements

### Requirement: Bundle layout and index
The knowledge base SHALL be an OKF 0.3 bundle in `knowledge/`: a `Procedure` under `procedures/` for each Bitext
intent whose answers give steps, and a `Policy` under `policies/` per category whose answers state rules. Every
intent MUST be the source of exactly one procedure or, when it has none, be cited by a policy. The root
`index.md` MUST declare `okf_version: "0.3"` and link every concept, and the bundle MUST pass the OKF validator
with `--strict`.

#### Scenario: Root index links every concept
- **GIVEN** the bundle in `knowledge/`
- **WHEN** it is loaded
- **THEN** every concept is linked from the root `index.md`
- **AND** every link in the root `index.md` that points into the bundle leads to a concept that exists

#### Scenario: Bundle passes strict validation
- **GIVEN** the bundle in `knowledge/`
- **WHEN** `make okf-validate` runs the OKF validator with `--strict`
- **THEN** it reports no errors and no warnings, and exits with status 0

#### Scenario: Every intent is covered by one procedure or a policy
- **GIVEN** the bundle in `knowledge/` and the list of Bitext intents recorded at download
- **WHEN** it is loaded
- **THEN** each intent is the source of exactly one `Procedure` under `procedures/`, or of none and then cited by at least one `Policy` under `policies/`
- **AND** no procedure cites an intent other than its own, and every intent cited anywhere is in the list

### Requirement: Rules stated once
Each rule the answers state (refund eligibility, accepted payment methods, delivery methods and times, support
channels and hours) SHALL be stated only in its `Policy`. A `Procedure` MUST hold only steps, MUST NOT repeat a
sentence of a policy, and MUST link with a relative Markdown link to every policy that cites its intent; that
policy MUST link back to it.

#### Scenario: A rule is stated in one concept only
- **GIVEN** the bundle in `knowledge/`
- **WHEN** the sentences of every procedure are compared with the sentences of every policy
- **THEN** no procedure sentence repeats a policy sentence, word for word or with at least 80% of its words the same
- **AND** every procedure whose intent a policy cites links to that policy with a relative Markdown link, and that policy links back to the procedure

### Requirement: Dataset revision, licence and placeholders
The root `index.md` SHALL declare the Bitext dataset's licence and explain that values in double braces are
placeholders from the Bitext answers and that the bundle sets no store-specific terms. `log.md` MUST record the
dataset's full commit hash, and `NOTICE` MUST state that the concepts derive from the Bitext dataset and are
shared under its licence.

#### Scenario: Log records the exact dataset revision
- **GIVEN** the bundle in `knowledge/` and the evidence file
- **WHEN** the creation entry of `log.md` is read
- **THEN** it records the Bitext dataset's full 40-character commit hash
- **AND** that hash equals the evidence file's revision, and every concept source's `resource` names it

#### Scenario: Bundle carries the dataset licence notice
- **GIVEN** the bundle in `knowledge/`
- **WHEN** its root `index.md` and `NOTICE` are read
- **THEN** the root `index.md` declares `license: CDLA-Sharing-1.0` and links to `NOTICE`
- **AND** `NOTICE` names the Bitext dataset and the CDLA-Sharing-1.0 licence, says the concepts are derived from the dataset and shared under the same licence, and links to the dataset and to the licence text

#### Scenario: The bundle index explains the placeholders
- **GIVEN** the bundle in `knowledge/` and the evidence file
- **WHEN** the body of the root `index.md` is read
- **THEN** it states that values written in double braces (`{{...}}`) are placeholders taken from the Bitext dataset's answers, with at least one example placeholder that appears in the evidence file
- **AND** it states that the bundle sets no store-specific terms

### Requirement: Concept provenance and review date
Every concept SHALL have `type` `Policy` or `Procedure`, a one-sentence `description`, `tags` as a list, and
`sources` naming the Bitext dataset at its pinned revision and the intent the content came from. `generated.by`
MUST be `claude-code/<model>`, `generated.at` a date-time with a `+05:30` offset, and `stale_after` 90 days after
`generated.at`. `log.md` MUST list every model that wrote a concept. Only a human reviewer adds `verified`.

#### Scenario: Every concept carries its provenance and review date
- **GIVEN** the bundle in `knowledge/`
- **WHEN** each concept is loaded
- **THEN** its type is `Policy` or `Procedure`, its tags are a list, and each source names the Bitext dataset and an intent
- **AND** `generated.by` is `claude-code/<model>` for a model listed in the creation entry of `log.md`, `generated.at` is a date-time with offset `+05:30`, and `stale_after` is exactly 90 days after `generated.at`

#### Scenario: Only humans verify concepts
- **GIVEN** the bundle in `knowledge/`
- **WHEN** each concept is loaded
- **THEN** every `verified` entry it has, if any, is by a `human:` actor

### Requirement: Provenance from the writing session
The stamping script SHALL take the writing model's name in a required `--model` argument, which Claude Code fills
with its own model name, and SHALL set `generated.by` to `claude-code/<model>`, `generated.at` to the current time
in `+05:30` and `stale_after` 90 days later. It MUST NOT use a model name fixed in code or config, and MUST
refuse, changing no file, when `--model` is missing or empty.

#### Scenario: Provenance names the model of the writing session
- **GIVEN** a new concept without `generated` or `stale_after`
- **WHEN** it is stamped with `--model model-b` at a fixed time
- **THEN** its `generated.by` is `claude-code/model-b`, its `generated.at` is that time with offset `+05:30`, and its `stale_after` is 90 days later
- **AND** its body and its other frontmatter are unchanged

#### Scenario: Stamping without a session model changes nothing
- **GIVEN** a new concept
- **WHEN** stamping runs without `--model`, or with `--model ""`, or with a `--model` value of only spaces
- **THEN** it exits with status 1 and an error saying that `--model` must name the model that wrote the concept
- **AND** the concept file is unchanged

### Requirement: Facts only from the cited answers
A concept MUST NOT state a number, as digits or as a number word, that does not appear in the answers of the Bitext
intents it cites. Placeholders such as `{{Order Number}}` MUST be kept exactly as they appear in those answers and
MUST NOT be replaced by invented values. Frontmatter, footnote definitions, link targets and ordered-list markers
are not checked.

#### Scenario: No concept states a number absent from its cited answers
- **GIVEN** the bundle in `knowledge/` and the evidence file holding, for each intent, the numbers in its answers
- **WHEN** the numbers in each concept are compared with those of the intents it cites
- **THEN** every number a concept states appears in the answers of at least one intent it cites

#### Scenario: Placeholders appear as in the cited answers
- **GIVEN** the bundle in `knowledge/` and the evidence file holding, for each intent, the placeholders in its answers
- **WHEN** the placeholders in each concept are compared with those of the intents it cites
- **THEN** every placeholder a concept contains appears, spelled the same, in the answers of an intent it cites

#### Scenario: An invented number or placeholder is reported
- **GIVEN** a concept citing an intent whose answers contain no `14`, `fourteen` or `{{Refund Window}}`, and whose body says "within fourteen days" and "within 14 days" and uses `{{Refund Window}}`
- **WHEN** the facts check runs
- **THEN** it reports the concept with the number `14` and the placeholder `{{Refund Window}}`

### Requirement: Loading the bundle
The loader SHALL parse a bundle into typed concepts: each Markdown file whose frontmatter has a non-empty `type`,
with its path without `.md` as its id, skipping other files and the reserved `index.md` and `log.md`, and SHALL
read each concept's locked hash from `verified.lock`. It MUST fail naming the file when a concept's frontmatter or
the lock does not parse, and naming the concept and `tokensaver okf unverify` when the lock names a missing one.

#### Scenario: Bundle loads into typed concepts
- **GIVEN** a bundle with two concepts, a root `index.md`, a `log.md` and a `README.md` without frontmatter
- **WHEN** it is loaded
- **THEN** it has exactly the two concepts, with ids such as `procedures/cancel-order`
- **AND** each concept's type, description, tags, sources, generated, verified, status, superseded_by, stale_after and body are read from its file

#### Scenario: Unparseable frontmatter names the file
- **GIVEN** a bundle with a concept whose frontmatter is not valid YAML
- **WHEN** it is loaded
- **THEN** loading fails with an error that names that file

#### Scenario: Broken verification lock fails loading
- **GIVEN** one bundle whose `verified.lock` is not valid JSON, and another whose `verified.lock` has an entry for `procedures/gone`, which does not exist
- **WHEN** each is loaded
- **THEN** loading fails with an error that names `verified.lock`
- **AND** for the second, the error names `procedures/gone`, says it is not in the bundle, and says to run `tokensaver okf unverify procedures/gone` if the concept was renamed or deleted

### Requirement: Concept usability
A concept SHALL be usable only when it has a current `human:` verification (not older than `generated.at`),
`verified.lock` maps it to a hash equal to its current content hash, its `status` is absent or `stable`, and the
current time is before its `stale_after`. A `draft`, `deprecated` or unknown status, a missing or different
locked hash, or a `stale_after` that does not parse MUST make it unusable.

#### Scenario: Unverified concept not usable
- **GIVEN** a concept with no `verified` entry and no lock entry, no `status` and a `stale_after` in the future
- **WHEN** its usability is checked
- **THEN** it is not usable

#### Scenario: Stale concept not usable
- **GIVEN** a concept verified by `human:reviewer` after its `generated.at`, with a matching locked hash, whose `stale_after` has passed
- **WHEN** its usability is checked
- **THEN** it is not usable

#### Scenario: Verified, current concept is usable
- **GIVEN** a concept verified by `human:reviewer` after its `generated.at`, with a matching locked hash, no `status` and a `stale_after` in the future
- **WHEN** its usability is checked
- **THEN** it is usable

#### Scenario: A verified draft is not usable
- **GIVEN** a concept with `status: draft`, verified by `human:reviewer` after its `generated.at`, with a matching locked hash and a `stale_after` in the future
- **WHEN** its usability is checked
- **THEN** it is not usable

#### Scenario: Outdated or machine verification does not count
- **GIVEN** one concept whose only verification by `human:reviewer` is older than its `generated.at`, and another verified only by `process:checker` after its `generated.at`, both with a matching locked hash
- **WHEN** their usability is checked
- **THEN** neither is usable

#### Scenario: Editing a verified concept's body by hand makes it unusable until re-verified
- **GIVEN** a concept verified with `tokensaver okf verify`, which is usable
- **WHEN** one word of its body is edited by hand and the bundle is loaded again
- **THEN** the concept is not usable, because its content hash no longer equals its locked hash
- **WHEN** the reviewer runs `tokensaver okf verify` on it again and the bundle is loaded again
- **THEN** it is usable, and `verified.lock` holds its new content hash

### Requirement: Recording a verification
`tokensaver okf verify <concept> --by <name>` SHALL, after the reviewer confirms interactively, append a
`verified` entry with actor `human:<name>` and the current time to the concept, and write the concept's current
content hash, actor and time to `verified.lock`. Without an interactive terminal and confirmation, or for an
unknown concept, it MUST refuse and change no file.

#### Scenario: Verify records the reviewer and the content hash
- **GIVEN** a fixture bundle with an unverified concept `procedures/cancel-order`
- **WHEN** the reviewer runs `tokensaver okf verify procedures/cancel-order --by asha` and confirms
- **THEN** the concept's `verified` list ends with an entry by `human:asha` at the current time with offset `+05:30`
- **AND** `verified.lock` maps `procedures/cancel-order` to its current content hash, with the same actor and time
- **AND** the concept's body and content hash are unchanged

#### Scenario: Verify or unverify refuses without an interactive confirmation
- **GIVEN** a fixture bundle with an unverified concept and a lock entry for another, verified concept
- **WHEN** `tokensaver okf verify` or `tokensaver okf unverify` runs with standard input that is not a terminal, or the reviewer does not confirm, or `verify` names a concept that does not exist, or `unverify` names one without a lock entry
- **THEN** it exits with status 1 and an error saying why
- **AND** no concept file and not `verified.lock` changes

### Requirement: Removing a lock entry
`tokensaver okf unverify <concept>` SHALL, after the reviewer confirms interactively, remove the concept's entry
from `verified.lock`, whether or not the concept still exists, and leave every concept file unchanged, so the
concept is not usable until verified again. Without an interactive terminal and confirmation, or when the lock has
no entry for the concept, it MUST refuse and change no file.

#### Scenario: Unverify removes the lock entry of a deleted concept so the bundle loads again
- **GIVEN** a fixture bundle whose `verified.lock` has entries for `procedures/cancel-order`, which exists, and `procedures/gone`, which does not, so loading fails
- **WHEN** the reviewer runs `tokensaver okf unverify procedures/gone` and confirms
- **THEN** `verified.lock` no longer has an entry for `procedures/gone`, and the entry for `procedures/cancel-order` is unchanged
- **AND** the bundle loads, and every concept file is unchanged

### Requirement: Replacement resolution
Resolving a concept SHALL follow `superseded_by` from each deprecated concept to the concept it names, until it
reaches a concept that is not deprecated, and return that concept. A concept that is not deprecated resolves to
itself. A missing target, a cycle, or a deprecated concept without `superseded_by` MUST resolve to nothing.

#### Scenario: Deprecated concept resolves to its replacement
- **GIVEN** a deprecated concept `policies/refunds-2025` whose `superseded_by` is `/policies/refunds.md`, and a concept `policies/refunds` that is not deprecated
- **WHEN** `policies/refunds-2025` is resolved
- **THEN** the result is `policies/refunds`

#### Scenario: Broken replacement chain resolves to nothing
- **GIVEN** a deprecated concept whose `superseded_by` names a file that does not exist, and two deprecated concepts that name each other
- **WHEN** each of them is resolved
- **THEN** each resolves to nothing

### Requirement: Content hash
Each concept SHALL have a content hash: the SHA-256 hex digest of its body after normalizing line endings to LF,
stripping trailing whitespace from each line and stripping blank lines at the start and end. Frontmatter MUST NOT
affect it, so adding `verified` or changing `stale_after` leaves the hash unchanged.

#### Scenario: Hash changes when the body changes
- **GIVEN** a concept loaded with a content hash
- **WHEN** one word of its body is changed and the bundle is loaded again
- **THEN** the concept's content hash is different

#### Scenario: Hash ignores frontmatter and whitespace-only edits
- **GIVEN** a concept loaded with a content hash
- **WHEN** a `verified` entry is added to its frontmatter, its `stale_after` is changed, and its line endings are changed to CRLF, and the bundle is loaded again
- **THEN** the concept's content hash is unchanged
