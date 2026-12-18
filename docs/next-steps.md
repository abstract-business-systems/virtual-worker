# Virtual Worker — Next Steps and Engineering Requirements

Source: [`docs/recordings/2.vtt`](recordings/2.vtt)
Additional sources: [`docs/recordings/3.vtt`](recordings/3.vtt),
[`docs/recordings/4.vtt`](recordings/4.vtt),
[`docs/recordings/5.vtt`](recordings/5.vtt),
[`docs/recordings/6.vtt`](recordings/6.vtt), and
[`docs/recordings/7.vtt`](recordings/7.vtt)

This document captures the priorities, decisions, and follow-up work from the
16 October meeting. It complements the product requirements in
[`requirements.md`](requirements.md); it does not replace them.

Meeting 2's container-worker priority and the sandbox decision, tests and known gaps are recorded in [`container-worker-notes.md`](container-worker-notes.md).

## Meeting outcome

The current prototype is moving in the right direction: it can join a Teams
meeting, use the browser to search, and speak in a way that does not sound
entirely scripted. The immediate priority is not to improve memory or perfect
the assistant's answers.

The next development gate is:

1. Design the conversation layer that reduces perceived delay.
2. Keep the measured latency findings available for later engineering work.
3. Measure the cost of a realistic meeting session.
4. Only then continue with broader assistant behavior and memory work.

Until the conversation and cost gates are reviewed, the implementation should
remain a thin, inspectable interface around the existing capabilities.

## M3–M5 conversation-layer checkpoint

The M3 latency measurement is complete and remains documented in
[`latency-findings.md`](latency-findings.md). M4 and M5 clarified the product
direction:

> The primary goal is to reduce perceived delay. Reducing actual technical
> latency is secondary.

### Conversation layer first

Friday needs a separate conversation layer in front of the content/reasoning
layer.

- Continuously process incoming speech enough to decide whether the user has
  finished a sentence and what state applies.
- Use simple states such as **listening**, **waiting**, and **acting**.
- In `waiting`, Friday may receive audio but should not process unrelated
  speech as a new task.
- When Friday decides to act, acknowledge what it is going to do and start the
  content task in the background.
- Give progress updates for work that takes longer than a normal response.
- If the user interrupts or says to wait, stop or pause the current task and
  follow the new conversational instruction.
- Let the conversation layer remain responsive while the content layer reasons.

The first design should cover one speaker and normal interruption. Speaker
identification, multiple simultaneous users, and live translation are later
layers.

### Next design deliverable

The design plan is drafted in
[`conversation-layer-plan.md`](conversation-layer-plan.md) — target
architecture, state machine, interaction timeline, first-phase scope, and open
questions — prepared for review with Viswanath before implementation.

### Validation of the layer-first order

The direction was validated against the measured baselines in
[`latency-findings.md`](latency-findings.md). The conclusion: the conversation
layer is the right primary focus, but not on its own.

- The acknowledgement itself is bounded by endpointing (~2 s), CPU STT
  (~1.5 s), and TTS startup (~2.45 s). Without streaming STT and streaming
  TTS, Friday's "quick" acknowledgement cannot start sounding before roughly
  3.5–5 seconds.
- Pure technical optimization has a small ceiling (~2 s from the model, ~2.5 s
  from TTS startup) and does not address the endpointing/STT block that
  dominates.
- Therefore streaming STT and streaming TTS are enabling work for the
  conversation layer and belong in the same first phase, not in a later one.

**First phase:** conversation layer (states, acknowledgement, interruption)
together with streaming STT and streaming TTS.

Open-source options for implementing this layer, including the Pipecat
recommendation, are documented in
[`conversation-layer-research.md`](conversation-layer-research.md). The options
and their trade-offs are also listed, without a final decision, in
[`conversation-layer-plan.md`](conversation-layer-plan.md), section
"Conversation layer — implementation options (not finalized)".

**Deferred:** the remaining technical optimizations — model changes, region and
provider changes, endpoint tuning.

## M6 follow-up — voice-model cost and Pipecat demo

The M6 1:1 aligned the plan. **Sequence: a quick cost comparison comes first
(it is small — voice and STT/TTS model costs, done fast), then the Pipecat
demo; the ranking answer can be prepared in parallel.** No latency-fixing or
conversation-layer implementation starts before these.

### 1. Cost comparison research (first — quick)

Native voice (speech-to-speech) model costs were never researched — earlier
work covered only STT and TTS models. Revisit the "costly" assumption with
real numbers, kept deliberately small and fast:

- Current cost of voice models that support background function calls, at the
  target scale: Friday in meetings roughly 6 hours/day for ~10 people.
- Cost of the voice STT and TTS models for the same path, as the non-voice
  side of the comparison.
- Assume prices fall (at least half in six months); know the current cost, but
  do not let it disqualify an approach prematurely.
- **Realtime model finding (primary — the M7 POC target, measured from our
  own probe run in `experiments/realtime-model-poc/`):** OpenAI
  `gpt-realtime-2.1-mini` is OpenAI-direct only (websocket Realtime API;
  OpenRouter carries no realtime models at all). Verified live in the POC:
  server-side voice-activity/turn detection works (`semantic_vad`),
  interruption semantics are built in, tool calling fires mid-voice, and
  **first-audio latency was ~1.7 s after input** — an ~80% cut vs. the
  7.77 s worker baseline. Token densities measured from the probe's usage
  objects: ~10 tokens/sec input, ~15 tokens/sec output. Costs at ~₹95/USD:

  | Realtime model | Per meeting-hour (listen 60 min + speak ~10 min) | Per month (~8 h/day, 5–6 days/week ≈ 190 meeting-hours) |
  |---|---|---|
  | Direct OpenAI | ~₹51 (~₹0.85/min) | **~₹9,800** |

  Scale note: one agent listening ~8 h/day, 5–6 days/week — not 24/7 and not
  the "6 h/day, 10 people" phrasing from M6. The earlier "thousands of
  dollars per month" concern is overstated.

  *Footnote (fallback comparison):* `gpt-audio-mini` over OpenRouter chat
  completions measures ~₹4/meeting-hour (**~₹780/month**) — 12× cheaper than
  the realtime path, already the worker's default TTS model, but it needs
  hand-built endpointing and barge-in (no server turn detection). Measured
  in `experiments/audio-model-poc/`; rate caveat: OpenRouter bills audio at
  text rates there ($0.60/M in, $2.40/M out), confirmed by our probe's
  actual usage cost.

### 2. Pipecat / realtime-model POC (after the cost check)

**Scope confirmed in M7:** the POC checks whether Pipecat and the OpenAI
realtime model can work for us — mimic Friday's current behavior, answer
questions, and ideally keep conversation memory. It may live inside the
virtual worker or be a standalone POC. Measure the output quality and the
associated cost. **Timebox: two hours maximum per POC**; after one hour if
stuck, ask Viswanath.

The raw probes are already run and measured (see
`experiments/realtime-model-poc/` and the footnote comparison in
`experiments/audio-model-poc/`):

1. **First-audio latency** — realtime model via OpenAI-direct: **~1.7 s
   after input** against the **7.77 s** baseline. ✓ measured
2. **Audio streaming behavior** — arrives in a few large bursts; playback
   start comfortably buffered. ✓ measured
3. **Tool calling mid-voice** — acknowledge + `get_meeting_context` in one
   voice response. ✓ measured
4. **Actual token usage and spend** — ~$0.003 per short exchange; ~₹9,800/month
   at the corrected scale. ✓ measured

Remaining for this step: wrap the same flow in a minimal Pipecat pipeline and
compare latency, effort, and framework overhead against the raw probe; the
result decides whether Pipecat adds enough to justify the dependency, and
whether Friday's final implementation could be built on the realtime model.

### 3. Ranking question (unanswered, in parallel)

Viswanath asked: if only one thing could be fixed, which — perceived delay or
technical latency — and why? Or how should the focus be split? Answer with a
quantified ranking (using the measured stage breakdown), not prose.

## Priority requirements

### 1. Latency measurement — current checkpoint complete

The local and live worker-path baselines have been measured. They record speech
capture and STT, model first-token time, TTS startup, first response audio, and
full response playback. The results are documented in
[`latency-findings.md`](latency-findings.md).

A specific cost target still needs to be agreed. Actual latency improvements are
secondary to making the conversation feel responsive.
### 2. Measure meeting cost

The system must measure the cost of running the worker in a normal meeting,
independently of whether the answer is correct.

The first cost test should:

1. keep the worker in a meeting for approximately 30 minutes;
2. allow participants to ask it questions and exercise the normal interaction
   path;
3. record model, speech, and other service usage;
4. calculate the cost for the session and, where possible, the cost per
   interaction and per meeting hour.

A spending budget or acceptable cost target still needs to be agreed. Cost
results must be available before committing to further model or feature work.

### 3. Keep the control layer thin and inspectable

The worker's control layer should be small. It should expose the computer,
meeting, account, and available actions to the assistant instead of encoding a
large collection of special-case behaviors in the agent.

Requirements:

- People must be able to inspect what the worker is doing while it operates.
- The worker should observe the current machine and meeting state and act from
  that information.
- Temporary instructions may be used to speed up development, but they should
  not become permanent hard-coded behavior without an explicit requirement.
- Examples of behavior must remain examples, not an unreviewed set of rigid
  rules.
- The system should keep memory and policy information separate from the thin
  interaction layer.

### 4. Operate as a normal company employee

The worker should be configured as a company employee with its own computer,
accounts, usernames, and permitted login steps. It should respond to events
that occur on that computer rather than being built only for one scripted demo.

Examples of expected event handling include:

- answering an incoming call when configured to do so;
- replying to a message when asked;
- carrying out an instruction given by a meeting participant;
- joining a meeting when it receives a valid invitation or instruction.

These examples must be implemented through the worker's general capabilities
and applicable company policy. They must not be treated as permission to take
arbitrary actions.

### 5. Provision a clean Teams identity

The prototype must use a dedicated Teams identity that can be safely operated
by the worker.

The setup must provide:

- a confirmed Teams account for the worker;
- a stable display name, currently **Friday**;
- the required account and computer access;
- credentials provisioned through the project's secure configuration process,
  never committed to the repository or placed in this document;
- a decision on whether existing chat history is retained, archived, or
  replaced with a new account/history.

The worker must not accidentally inherit or expose another person's private
conversation history. Resetting or replacing an account is preferred if its
existing history or profile makes the test ambiguous.

### 6. Validate calls and messages as real interactions

After the clean account is available, the team must test the worker in the
Teams environment rather than only changing its prompt or display name.

The test should verify that it can:

1. remain available in the Teams context;
2. receive and answer an incoming call when instructed;
3. send a message to a specified person when asked;
4. identify itself as Friday when communicating;
5. avoid responding to events or people outside its authorization.

The test should capture failures such as missed calls, excessive response
delay, repeated responses, or responses that merely repeat a generic prompt.

## Ordered implementation plan

### Phase 1 — Benchmark the current prototype

- Add timestamped instrumentation to the interaction pipeline.
- Run a controlled meeting session with several questions and commands.
- Produce a latency report with per-stage and end-to-end timings.
- Run an approximately 30-minute session and produce a cost report.
- Record the models, speech services, configuration, and workload used for
  both reports so the results are reproducible.

### Phase 2 — Remove the largest latency and cost problems

- Use the latency report to identify the slowest stages.
- Propose one or more concrete changes to reduce round-trip time.
- Compare the cost of the current model/service composition with alternatives.
- Re-run the same benchmark after each material change.
- Do not expand the feature set until the team has reviewed the results and
  agreed on acceptable latency and cost.

### Phase 3 — Prepare and test the worker identity

- Create or reset the dedicated Teams account.
- Set the display name to Friday and remove unrelated profile/history state.
- Provision access using the secure deployment configuration.
- Confirm that the worker can join the target meeting and stay available.
- Test incoming calls and outgoing messages with non-sensitive test content.

### Phase 4 — Continue product development

Once the latency and cost gates pass:

- improve the worker's ability to respond to calls, messages, and meeting
  instructions;
- define how policy documents and current machine information are combined;
- revisit memory correctness and meeting-history behavior;
- decide whether old chat history should be archived or discarded;
- expand the worker's event handling only after each action has an explicit
  authorization and test case.

## Explicitly deferred for now

The following topics were discussed but are not the immediate priority:

- making the worker's memory and answers fully correct;
- optimizing repeated speech or other conversational bugs;
- adding a large set of hard-coded action rules;
- deciding whether the current account's chat history should be deleted or
  archived;
- expanding the worker beyond the current Teams-based test;
- adding more advanced employee workflows before the latency and cost
  measurements are complete.

## Acceptance criteria for the next checkpoint

The next checkpoint is complete when:

- a reproducible latency report exists for a realistic meeting interaction;
- a reproducible cost report exists for an approximately 30-minute meeting;
- the largest latency and cost drivers have an agreed improvement plan;
- the worker can use a clean, dedicated Teams identity named Friday;
- a human can inspect the worker's current state and actions while it runs;
- call handling and message sending have been tested with authorized test
  participants;
- no credentials or private account history are stored in the repository;
- the team has explicitly agreed on the latency target, cost budget, and
  account-history policy before broader feature development resumes.

## Open decisions

- What end-to-end latency is acceptable for a spoken interaction?
- What meeting-hour and per-interaction cost is acceptable?
- Which model/service composition should be used after benchmarking?
- Should the existing Teams account be reset, archived, or replaced?
- Which calls, messages, and computer events may Friday handle without an
  additional confirmation?
- Which policy document is authoritative when a user instruction conflicts
  with a configured policy?
- What level of live inspection, logging, and audit history is required?

## Conversation-layer experiments — concluded (30 October)

All M7/M8 experiments are complete and live-tested; results and the
discussion material for the architecture review are in
[`architecture-discussion.md`](architecture-discussion.md):

- Three talkable implementations (Pipecat+realtime, raw realtime,
  OpenRouter audio path), each with `run.sh` presets and model
  configuration in `models.ini` (voice/think split included).
- Measured: realtime ~1.1–1.6 s first audio (~₹9,800/mo at 190 h),
  cheap path ~2.4 s (~₹780/mo), voice/think cascade ~3.5 s (~₹800–900/mo).
- User verdicts: realtime paths feel best; Pipecat slightly more natural
  than the hand-built raw layer; cheap path uniquely survives network drops.
- Verified: server-side turn detection never commits on
  `gpt-realtime-2.1-mini` (client VAD mandatory); the framework adds no
  latency; model swapping is configuration, not code.

Remaining before the next development phase: the architecture review with
the architect (doc above), then wire the chosen flow into the worker's
virtual-mic path with real worker tools.

## Three-mode CLI (2 November) — open items

The three conversation modes (`realtime` / `audio` / `separate`) now live in
`experiments/pipecat-poc` behind one `run.sh`, with the bash tool, workdir,
mic-transcript display (`You:`), colored output, and token-based cost
accounting (per-turn and per-session token buckets, in/out and audio/text,
with session reports written to `results/`).

Open items:

1. **CLI "jank" investigation** — the lean colored output feels slightly
   janky in live use; cause unclear (terminal/OS rendering vs. our output
   cadence). Reproduce, isolate, and smooth it.
2. **Verify token accounting live** — per-turn and session token buckets
   (in/out, audio/text, cached) are implemented and self-tested with
   recorded fixtures; confirm against a live multi-turn session and a real
   bill. Realtime text-token pricing assumes the mini text-family rate
   ($0.60/$2.40 per M) — reconcile with OpenAI's actual list price.

## M11 roadmap — shared thinking model, comparison, and integration

Source: [`recordings/11.vtt`](recordings/11.vtt), added 4 November 2026;
[meeting summary and action items](meetings.md). The transcript does not state
its recording date. These are requirements for upcoming work, not completed
features or authorization to start implementations during transcript ingestion.

**Implementation follow-up (5 November):** shared reasoning is implemented,
managed background jobs passed the three-mode counting/conversation regression,
and the automatic full/mini/separate/realtime sweep has run. See
[`autonomous-wrap-up.md`](autonomous-wrap-up.md) for current results, failed
candidates and parked items; historical receipts remain in
[`poc-baseline-status.md`](poc-baseline-status.md). Public list rates/cache were
checked, but bill and human-quality review remain open. The read-only Friday
context bridge is not full deployed voice integration.

Pi remains a bash workflow, not a new SDK. The speech-driven test demonstrated
Friday invoking Pi to create a working game, but it did not reliably background
the coding work, and follow-up changes were not accepted. Do not substitute a
standalone/prebuilt game or label the whole example complete. This bounded
orchestration investigation is parked for targeted follow-up. Full worker voice
routing, real meeting validation and the authorized Excel Online demo remain.

The agreed engineering sequence is:

1. **Common thinking model first** (00:06–00:25): use the same reasoning model
   across realtime, audio and separate. Make it configurable if practical;
   hard-coding is acceptable if configuration would add significant effort.
   This makes M10's common-inference investigation an explicit implementation
   requirement. The current native inference-separation gap remains open.
2. **Compare full audio against audio mini** (00:25–01:33): try mini to reduce
   response latency and audio cost, ask questions, and retain completion and
   latency results. Roughly two-second latency is an expectation to test,
   not an established measurement. This reopens mini as an experiment after
   the full-model quality baseline; it does not silently replace that baseline
   or drop separate mode.
3. **Finalize and measure three candidates** (01:33–01:56): keep the thinking
   model common and use the existing agent test to measure response latency
   and monetary cost per minute of conversation. Retain M10's measurement
   definitions and disclose any inference that cannot actually be separated.
4. **Integrate with Friday**, preserving existing capabilities while reducing
   latency (01:56–02:24; 04:17–04:31).
5. **Integrate with Pi** (01:56–04:17): a spoken request should create a simple
   game, start it, and provide a usable link or open the page in the browser.
   Planning/task execution should remain usable through Pi. Text need not
   originate from Pipecat; the surrounding orchestration can provide it.

**Steps 4 and 5 can be done in either order.** Viswanath treats them as the same
priority and leaves the choice to engineering; Pi-first may be simpler and
provide hands-on experience with the voice approaches. The example game name
is inconsistent in the raw transcript, so no exact game type is mandated.

After integration, prepare a meeting demo of coding and follow-up changes,
plus operating Excel Online in a browser according to spoken instructions
(04:39–05:39). Use only authorized accounts and keep credentials out of source
control. Screen sharing was suggested, not made a required acceptance test.
Provide a rough timeline for this roadmap (05:46–06:02); the transcript contains
no agreed duration or delivery date.

## M13 review — numbers accepted, perceived-delay mechanism, and remaining measurements (6 November)

Viswanath reviewed the latency table (`latency-results.md`). Outcomes:

1. **Numbers accepted.** The stage breakdown (silence wait, STT 1.77 s,
   thinking, voice) is what he wanted; **full-reply latency does not matter —
   only the first word.** The realtime 7.5 s in-stream transcription spike is
   accepted as a one-off ("no issues, not a problem"); root-cause work is not
   blocking.
2. **Audio approach still owes its Teams number** (gpt-audio full, the
   quality-qualified set): latency first, then cost. This completes the
   3-approach × 2-measure matrix.
3. **Teams transport echo experiment (no code):** without Friday, join the
   meeting from a phone/speaker without headphones, make a distinct
   noise/click, record the meeting, and measure when the echo of that noise
   comes back. That gives the platform's real end-to-end delay.
4. **Platform-latency research (~30 min):** 95th-percentile round-trip
   latency for Teams and Google Meet (they differ; Meet reportedly works on
   low bandwidth), and what delay is perceivable/acceptable for humans —
   working assumption ~600 ms platform budget. Then check Friday's perceived
   delay against that budget.
5. **Perceived-delay mechanism (the main build item)** — when a task starts,
   Friday acknowledges immediately ("I'm on it"); a backend watcher (the
   existing job watcher suffices; it need not be per-task) answers status
   questions instantly ("are you working?" → "yes, still working"); long
   tasks get an ETA ("back to you in 10–15 minutes"); and when a background
   task finishes, **Friday proactively comes back to the user with the
   result** instead of waiting to be pinged (observed gap: after the
   snake-game task the user had to ping to learn the outcome).

Agreed order: measure audio's Teams latency → then its cost → then check the
perceived-delay budget against the research.
