# Architecture

*Last updated: 2026-08-14 (Phase 1 — foundations)*

> **Status: in construction.** Phase 1 of `docs/plans/live-seminar-transcriber.md` has landed: the
> application skeleton and the configuration system. The pipeline stages below are documented as the
> agreed design and are built phase by phase. Each section notes what exists.

## What this application is

A **single-user local application** that continuously captures audio from a microphone or from system
playback, transcribes it in near-real-time through a pluggable speech model, maintains a growing
timestamped transcript, and exposes that transcript to a language model so the user can ask questions
about a talk while it is happening.

The driving use case is attending a seminar on an unfamiliar topic. That shapes every decision:
sessions run 45–120 minutes, so memory and compute must be flat over time; the content is jargon-heavy,
so transcription errors on technical terms are the dominant failure mode; the user reads rather than
listens to the output, so 2–4 seconds of latency is acceptable and worth trading for accuracy.

**Superseded model.** This repository was initialized around an *upload a file, poll a job* transcription
service. That model is gone — see Decision **D-010**. There is no upload endpoint, no job queue, and no
job identifier. The unit of work is a live **session**, not a file.

## Application mode

**Mode G — API plus separate frontend**, with one adjustment: the frontend is server-rendered from the
same process rather than being a separately built Node application (Decision **D-011**). The three-way
split of `web/backend/`, `web/frontend/`, and `web/shared/` is unchanged; what changed is that
`web/frontend/` holds Jinja2 templates, CSS, and ES modules with no build step, instead of a React
application with an npm toolchain.

The backend still owns the entire pipeline and publishes a complete HTTP plus WebSocket contract. A
packaged desktop shell could serve exactly the same frontend later without touching the backend — the
contract is what keeps that option open, and choosing the packaging is not urgent.

> **Not to be confused with capture mode.** "Application mode" above is the *repository layout*
> vocabulary from `docs/skills/repository-structure/`. What a session is *doing* is a **capture
> mode**, described next. The collision is unfortunate and predates the expansion; both names are
> load-bearing in their own document, so neither was renamed.

## Capture modes

*Decision **D-020**. Vocabulary: `web/backend/app/services/session/modes.py`, mirrored in
`web/frontend/static/js/core/modes.js`. Interface: `docs/design-system.md` § Capture Modes.*

A session runs in one of three capture modes, fixed when it starts and not changeable while it runs.
The mode determines which stages of the pipeline below are started at all — it is not a display
setting.

| Mode | Capture | Streaming engine | Recording sink | Video | Transcript produced |
|---|---|---|---|---|---|
| `live` | Device | **Running** | — | — | As it arrives |
| `recorded` | Device | **Not started** | WAV | — | One batch pass, on stop |
| `window` | Device + portal screen-cast | Optional | WAV | Optional | Live, or batch, or both |

Three consequences worth stating separately, because each is a constraint on everything downstream:

- **`recorded` runs no inference during capture.** That is the mode's reason to exist: a laptop
  records a two-hour talk at the cost of writing a WAV, and pays the transcription cost once,
  afterwards, with full context available. The LocalAgreement commit policy is deliberately bypassed
  for that pass — agreement exists to decide what is safe to show before the audio has finished
  arriving, and when it has finished arriving the right answer is simply to transcribe it.

- **A session may hold more than one transcript.** When `window` mode runs live *and* post-process
  transcription, both results are kept as separate revisions rather than one overwriting the other.
  The live transcript is what the user watched and what any chat citation points into; replacing it
  would invalidate a conversation that already happened. This is the additive principle D-018
  established for polished blocks, applied again.

- **`window` capture is a negotiated stream, not a screen grab.** Under Wayland an application
  cannot enumerate windows or read another window's pixels. The only route is
  `org.freedesktop.portal.ScreenCast` over D-Bus: the compositor shows its own picker, the user
  consents, and the application receives a PipeWire node it may read. This puts a permission dialog
  that can be declined in the middle of the mode, and it means the application never learns what
  windows exist. See **D-022**.

- **`window` audio is a separate capture, and it may be wider than the window.** The portal carries
  video only, so the window's sound is captured from PipeWire alongside it — ideally as an additive
  tap on the application's own playback nodes, which leaves the audio playing on the user's speakers
  (D-027). That tap cannot always deliver: a `pipewire-pulse` client's output does not reach an
  additive second sink on PipeWire 1.6.8, and the failure is silent — every link reads `active`,
  every node `running`, every gain 1.0, and the capture is bit-exact zeros. The session detects this
  by asking the tap and the machine's own output *together*, because only the combination "tap
  silent, speakers audible" distinguishes a dead tap from a paused video. On that verdict the
  capture widens to the machine's whole output and says so over the `error` channel: a wider
  recording still contains what was asked for, and an empty one contains nothing. See **D-030**.

- **The transcript store outlives its session, deliberately.** It is held open for reading until the
  next session starts, because the questions people ask about a talk mostly come *after* it: a
  summary, a definition, what was missed. Closing it at the moment a session ended left the
  assistant refusing every question, a reload showing an empty transcript, and the session clock
  reading zero — one line, and all three read to the user as separate bugs. The record on disk was
  never at risk; what was missing was a handle to read it through. See **D-031**.
- **That slot is also how a past recording comes back.** Opening one from Recordings retains *its*
  store instead (`TranscriptionPassMixin.view_recording`), and the manager remembers which
  recording the user chose so the page can say so. Nothing that reads a transcript knows the
  difference, which is the point: one slot and one precedence rule rather than two. See **D-076**.

## The pipeline

```text
   microphone / system loopback / WAV file
                    │
                    ▼
   ┌────────────────────────────┐
   │ 1. AUDIO CAPTURE           │  services/audio/
   │    16 kHz mono float32     │  canonical format enforced here and nowhere else
   └──────────────┬─────────────┘
                  │  fixed-size frames, ring-buffered, never blocking
                  ▼
   ┌────────────────────────────┐
   │ 2. VOICE ACTIVITY          │  services/vad/
   │    speech flag + pauses    │  hysteresis shared across detectors
   └──────────────┬─────────────┘
                  ▼
   ┌────────────────────────────┐        ┌──────────────────────────┐
   │ 4. STREAMING ENGINE        │◄──────►│ 3. ASR ABSTRACTION       │
   │    services/streaming/     │        │    services/asr/  SEAM A │
   │    buffer · commit · trim  │        │    mock · faster-whisper │
   │                            │        │    · cohere-transcribe   │
   │                            │        │    + invented-speech     │
   │                            │        │      filter (D-019)      │
   └──────────────┬─────────────┘        └──────────────────────────┘
                  │  committed segments + a single hypothesis tail
                  ▼
   ┌────────────────────────────┐
   │ 5. TRANSCRIPT STORE        │  services/transcript/ — SQLite, append-only
   └──────────────┬─────────────┘
                  ├──────────────────────────► TRANSPORT ──► browser
                  ▼
   ┌────────────────────────────┐
   │ 6. CONTEXT PIPELINE        │  services/context/ — summaries, glossary, chunks
   │    POLISH PASS             │  services/polish/  — a minute at a time, for reading
   │                            │  flatten → rewrite → reconcile → check
   └──────────────┬─────────────┘
                  ├──────────────────────────► TRANSPORT ──► browser
                  ▼
   ┌────────────────────────────┐        ┌──────────────────────────┐
   │ 8. CHAT ORCHESTRATOR       │◄──────►│ 7. LLM ABSTRACTION       │
   │    services/chat/          │        │    services/llm/  SEAM B │
   └──────────────┬─────────────┘        └──────────────────────────┘
                  └──────────────────────────► TRANSPORT ──► browser
```

## The two seams

The whole design rests on two swap points. Everything else is plumbing that can be rewritten later.

| Seam | Location | What it buys |
|---|---|---|
| **A — ASR interface** | `web/backend/app/services/asr/contract.py` | Swapping speech models is a configuration value, not a rewrite. The streaming engine never learns which model it is driving. |
| **B — LLM interface** | `web/backend/app/services/llm/contract.py` | Switching between a local server and a hosted API is a mode setting. One OpenAI-compatible client covers Ollama, llama.cpp, LM Studio, vLLM, LocalAI, and OpenAI itself. |

## Design constraints

These are invariants, not preferences. Each names the failure it prevents.

| # | Constraint | Violation produces |
|---|---|---|
| C1 | The in-memory audio buffer must not grow with session length | Gigabytes consumed; inference time grows without limit |
| C2 | Per-iteration compute is roughly constant | The transcriber falls progressively behind and never recovers |
| C3 | Real-time factor stays above 1 | Unrecoverable lag; the queue grows without bound |
| C4 | Committed text is immutable | The reading position jumps; LLM context contradicts what the user saw |
| C5 | Capture never blocks on transcription | Dropped audio, silently lost words |
| C6 | The streaming engine is model-agnostic | Swapping models means rewriting the hard part |

## Layer responsibilities

| Layer | Location | Owns | Must not |
|---|---|---|---|
| Templates | `web/frontend/templates/` | Page structure, server-rendered markup | Hold behaviour; that is the JS modules' job |
| Static modules | `web/frontend/static/js/` | Client state, event handling, rendering | Duplicate a rule the backend also enforces |
| Contracts | `web/shared/contracts/` | OpenAPI spec, WebSocket event schema | Contain logic |
| Routes | `web/backend/app/routes/` | HTTP shape, validation, status codes | Contain business logic |
| Transport | `web/backend/app/transport/` | WebSocket hub, event fan-out, replay | Know about the pipeline's internals |
| Schemas | `web/backend/app/schemas/` | Request and response validation | Reach into storage |
| Services | `web/backend/app/services/` | The entire pipeline | Know about HTTP |
| Models | `web/backend/app/models/` | Persistence shape | Contain business logic |
| Config | `web/backend/app/config/` | Layered settings, presets, credentials | Store a secret in a file |

The rule that matters: **routes stay thin, services hold the work, and the frontend never
reimplements a backend rule.**

## Concurrency model

Four workers connected by queues. This structure is what satisfies **C5**.

| Worker | Priority | May block? | Queue behaviour |
|---|---|---|---|
| Capture | Highest | **Never** | Writes into a bounded ring buffer; drop-oldest on overflow, and every drop is counted |
| ASR / streaming engine | High | Yes — this is the expensive one | Reads the bounded capture queue |
| Context pipeline | Low | Yes, and interruptible | Must never delay a chat request or contend for the GPU |
| Chat | On demand | Yes | Cancellable in flight |
| Transport | Responsive | Never on the event path | Hypothesis events coalesce to the latest; committed events are never dropped |

One server process, `asyncio` for transport, dedicated threads for capture and inference. Python's
global interpreter lock is tolerable because inference libraries release it during native
computation.

**The speech model runs in a process of its own (D-071).** It was designed as an escape hatch
against capture stalls and was never needed for that. It was built on 2026-09-18 for a different
reason: a GPU memory fault is not an exception, and the ROCm runtime answers one by aborting the
process that made it, which ended the server and two recordings. `services/asr/isolated.py` puts
a GPU backend behind the same `AsrBackend` contract, running in `services/asr/worker.py`. A worker
that dies or hangs is replaced and its pass made again, in about a second. Three crashes in ten
minutes move the model to the CPU. The server's death is end-of-file on the worker's socket, so
the worker never outlives it.

**The speech model and a local language model take turns on a shared GPU (D-072).** A
language-model request waits out the current speech pass, and a speech pass waits up to
`asr.gpu_turn_wait_s` (4 s, inside the capture queue's 6.4 s of slack) for requests to finish,
then runs anyway rather than drop audio. `services/gpu/turns.py` holds the state. Every request
also asks the model not to think (D-073), which keeps the generations short enough to fit inside
that wait.

**The video recorder cannot outlive the server (D-074).** It is started with a parent-death
`SIGINT`, which `gst-launch-1.0 -e` turns into a finalised file. Start-up finalises any recorder an
earlier server left behind.

## Configuration

Four layers resolved in order, each overriding the last: **built-in defaults → user config file →
session overrides → runtime UI changes**. Only sparse overlays are stored above the defaults, so a
default that changes in a later release reaches users who never touched that setting.

Every setting is classified by what changing it costs — **live**, **restart-stage**, or
**restart-session** — and the frontend reads that classification to decide whether to warn the user.
See `web/backend/app/config/hotswap.py`.

Three presets ship rather than expecting twenty parameters to be tuned by hand: **Accuracy**,
**Balanced** (the default), and **Low resource**.

## Authentication and multi-user support

**None, deliberately.** This is a single-user local application bound to `127.0.0.1`. There are no user
records, no sessions in the auth sense, and no data isolation, because there is exactly one user and
the data never leaves their machine.

This is a decision, not an omission. If the application is ever exposed beyond loopback, an
authentication model must be designed first — an unauthenticated transcript endpoint on a network
interface publishes the contents of a private room.

## Privacy

Architectural, not cosmetic:

- **Local-only is a genuine option.** With a local ASR model and a local LLM, no audio and no text
  leaves the machine.
- **Data flow is visible.** The frontend shows *fully local* or *sending data to \<provider\>* in the
  header, derived from whether both the ASR model and the LLM provider are local. It is not a buried
  setting.
- **Audio retention defaults to off**, with the disk and consent implications stated in plain language
  at the point of the setting.
- **Transcript content is never written to application logs.**
- **Credentials never enter the config file, the logs, or any response to the frontend.** The frontend
  learns only whether a credential is present.

## Failure handling

The guiding principle: **transcription is the critical path.** An LLM failure must never stop
transcription. A chat error is an inconvenience; a lost transcript is a ruined seminar.

| Failure | Detection | Response |
|---|---|---|
| Audio device disconnected | Stream error, or level flat at zero | Notify, offer reselection, keep the transcript intact |
| Model fails to load | Load exception | Name the likely cause — VRAM, missing file, wrong device — and offer a smaller model |
| Out of GPU memory | Allocation error | Fall back to CPU or a smaller model, and say that it happened |
| Real-time factor below 1 | Rising queue depth | Persistent warning naming a specific remedy, with a control to apply it |
| LLM endpoint unreachable | Connection error | Distinguish *not running* from *wrong URL* from *auth rejected*; transcription is unaffected |
| Polish pass fails, or rewrites rather than tidies | LLM error, or the length guard in `services/polish/guard.py` | Emit no block. The page keeps showing raw segments, which is what it shows with no model at all — the fallback is the ordinary state, not a degraded one |
| Polish pass invents or loses a timestamp | `reconcile_timestamps` against the markers that were actually supplied | Drop the unaccounted-for marker; if none survives, fall back to the block's own start. A wrong timestamp is worse than a missing one — it is indistinguishable from a real one until the reader clicks it |
| The speech model invents text on silence or noise | The model's own `no_speech_prob`, then a list of the phrases it emits over non-speech (`services/asr/hallucination.py`) | Discard the pass, count it, and log what was dropped. The count appears in the status bar once non-zero, because the filter's own failure mode — deleting real speech — is otherwise invisible |
| Repetition loop | N-gram detector | Truncate, force-commit, log |
| Disk full | Write error | Warn early, keep the transcript in memory, do not crash |

## Open architectural questions

| Question | Status |
|---|---|
| Eventual packaging — browser plus local server, or a desktop shell | Open. The contract keeps both available; the choice is the user's. |
| Default ASR model and compute device | Open. Depends on the user's hardware and must be benchmarked locally. A conservative default ships. |
| Process split for ASR | **Built (D-071)** — for GPU faults, not capture stalls. The GPU backend runs in a supervised worker process; the mock stays in-process. |
| Embeddings-based retrieval | Deferred. Keyword search over SQLite FTS5 is expected to be sufficient for single-talk sessions. |
| Speaker diarisation | Out of scope for v1. The segment model reserves an optional `speaker` field so adding it later is not a migration. |

Tracked in `docs/checklist.md`.
