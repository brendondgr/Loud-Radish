# Plans

Implementation and handoff plans live here, one file per topic:
`docs/plans/<short-kebab-topic>.md`.

Follow the format in [../skills/planner/planner.md](../skills/planner/planner.md) and the project
conventions in [../skills/planner/SKILL.md](../skills/planner/SKILL.md).

## Rules

- Any work spanning more than one session, or more than roughly three non-trivial steps, gets a plan
  **before** implementation.
- A plan is a handoff artifact. Another agent must be able to resume from it cold, without the
  conversation that produced it — so name concrete files, modules, and commands.
- Update phase status as work lands. Mark finished plans complete; do not delete them.
- Every phase names its verification step and which `docs/` files it updates.

## Index

| Plan | Topic | Status |
|---|---|---|
| [live-seminar-transcriber.md](live-seminar-transcriber.md) | Full vertical slice — live audio capture, streaming ASR, transcript store, LLM chat, and the Jinja2 + ES module frontend | Complete (14 / 14 phases) |
| [minute-based-transcript-polish.md](minute-based-transcript-polish.md) | A background pass that rewrites each finished minute of transcript into clean block text, without changing what was said | Complete (7 / 7 steps) |
| [transcript-polish-refinements.md](transcript-polish-refinements.md) | Dialogue accuracy: spoken code references written properly, timestamps retained for retrieval, and continuous prose instead of constant line breaks | Complete (5 / 5 steps) |
| [asr-hallucination-suppression.md](asr-hallucination-suppression.md) | Stop the speech model inventing "thank you", "bye", and stray words on room noise and silence | Complete (4 / 4 steps) |
| [capture-hardening.md](capture-hardening.md) | Executing the research findings: caps-driven geometry, runtime assertions, the measurement sidecar, monitor-pane reconciliation, hardware AV1 encoding, and per-window audio | **Complete (7 / 7)** |
| [capture-research-findings.md](capture-research-findings.md) | External research answering the brief: what is spec, what is proven, what to stop tracking | Reference |
| [capture-research-brief.md](capture-research-brief.md) | What has been measured on this machine, what that rules out, and the questions genuinely open for external research | Reference |
| [window-capture-repair.md](window-capture-repair.md) | Window recording repaired against the machine rather than the test double: recorded resolution, repeated portal dialogs, the live preview, window audio instead of the microphone, immediate stop, and timestamps that correlate | **Complete (8 / 8)** |
| [four-reported-faults.md](four-reported-faults.md) | Four faults reported together: the assistant's rejected system message, copied timestamps of zero, window audio refused by its own guard, and forced commits that drop speech | **Complete (5 / 5)** |
| [duplicate-final-transcript.md](duplicate-final-transcript.md) | The finished result showed the rewritten transcript and then the whole raw one again: one transcription pass is displayed and exported, never the union of both | **Complete (4 / 4)** |
| [questions-after-a-session-ends.md](questions-after-a-session-ends.md) | The assistant refused every question once a session stopped, because teardown closed the transcript store: the finished store stays readable until the next session starts | **Complete (3 / 3)** |
| [recording-folders-and-web-export.md](recording-folders-and-web-export.md) | One folder per recording, a transcription pass that leaves the interface usable, a labelled Recordings button with media indicators, and a self-contained HTML web-app export | **Complete (6 / 6)** |
| [five-recording-faults.md](five-recording-faults.md) | Five faults reported against one recording: a stopped session calling itself live, an Audio chip that read false when all was well, doubled counts, a transcript the page never asked for, two copies of every video, and sound running ahead of the picture | **Complete (5 / 5)** |
| [capture-resilience-and-export.md](capture-resilience-and-export.md) | A Zoom seminar that stopped recording partway through: stall detection, portal resume and segment stitching, the mux that stops destroying audio, the user's conversation split out of the shared export, and a post-recording export window with quality options, projected sizes, and staged progress | **Complete (9 / 9)** |
| [silent-recordings-and-quality.md](silent-recordings-and-quality.md) | Recordings that came back silent, and the encoder quality that produced them | **Complete (4 / 4)** |
| [loud-radish-rebrand.md](loud-radish-rebrand.md) | Rebranding the project as **Loud Radish — Live Audio & Video Transcriber**: one module owns the name, and every identifier it put on the machine is renamed with a path that adopts the old one | **Complete (8 / 8)** |
| [tray-restart-clutter-and-interruptible-work.md](tray-restart-clutter-and-interruptible-work.md) | The tray icon exported to D-Bus, the last transcript reopened after a restart, 679 empty session databases pruned safely, and pausing, resuming and cancelling both a recording and a transcription pass | **Complete (10 / 10)** |
| [shortcuts-dictation-and-the-open-list.md](shortcuts-dictation-and-the-open-list.md) | Global shortcuts that actually fire, dictation from a keypress to the clipboard and into the focused window, a microphone picker and a native settings window in the tray, and Part 4 of the checklist closed out | **Complete (10 / 10)** |
| [pause-aligned-batch-and-open-items.md](pause-aligned-batch-and-open-items.md) | Six checklist items closed by code: the batch pass cut at pauses with a pause-aligned checkpoint, a dictation whose tidy overlaps its transcription, a bootstrap so a bare `uv run` cannot break the GPU wheel, single-pass range and search reads, and an export that names its revision | **Complete (7 / 7)** |
| [editable-rewrite-instructions.md](editable-rewrite-instructions.md) | Both instruction lists that rewrite transcribed speech become settings, with a blank field meaning the text that shipped, and every output guard exposed so an edit is not silently reversed | **Complete (7 / 7)** |
| [gpu-fault-isolation.md](gpu-fault-isolation.md) | Two recordings killed by a GPU memory fault: the speech model in its own supervised process, turns on a GPU shared with a local language model, no reasoning on any request, and a video recorder that finalises when the server dies | **Complete (5 / 5)** |
| [unified-record-sheet.md](unified-record-sheet.md) | The Live / Recorded / Window switch replaced by one record sheet behind Start recording: what to record, which input, when to transcribe, and video — with capture options honoured in every mode | **Complete (6 / 6)** |
| [recordings-on-the-main-screen.md](recordings-on-the-main-screen.md) | Bring a past recording back to the main screen to ask about it; transcribe audio- or video-only recordings (and media folders with no database) only on the user's approval; one recording window in place of several Export buttons | **Complete (6 / 6)** |
| [mixed-audio-and-steady-video.md](mixed-audio-and-steady-video.md) | A window's sound and the microphone recorded together, with live 0–100 % volume and mute per input; and one fixed video canvas so resizing or moving a window no longer stalls the recording | **Complete (7 / 7)** |
| [cohere-transcribe-engine.md](cohere-transcribe-engine.md) | Cohere Transcribe 2 (2B) and Nano as a second speech engine through transcribe.cpp, measured on this machine first, with Whisper kept as the default | **Complete (6 / 6)** |

## The multi-mode expansion

Five plans, written together and executed in order. The application grows from one thing it can do —
live transcription — to three capture modes plus a desktop presence. Plans 1 and 2 are the interface;
3 and 4 are the two new modes; 5 makes the whole thing resident on the machine.

| # | Plan | Topic | Status |
|---|---|---|---|
| 1 | [multi-mode-ui-design.md](multi-mode-ui-design.md) | The mode and run-state vocabulary, the header's two controls, the pre-flight sheet, and the monitor pane — specified, not built | **Complete (5 / 5)** |
| 2 | [multi-mode-ui-implementation.md](multi-mode-ui-implementation.md) | Building it: mode selector, six-state record control, pre-flight sheet, third pane, mode carried through the API | **Complete (6 / 6)** |
| 3 | [recorded-transcription.md](recorded-transcription.md) | Toggle on to capture audio with no inference; toggle off to transcribe the whole file in one pass | **Complete (6 / 6)** |
| 4 | [window-recording-transcription.md](window-recording-transcription.md) | Wayland portal window capture, optional video, live and post-process transcription, the monitor pane, transcript revisions | **Complete (7 / 7)** |
| 5 | [system-integration.md](system-integration.md) | Autostart, a tray companion process drawing the Aperture microphone, global keybinds, and a keybind settings tab | **Complete (6 / 6)**, with the tray's D-Bus export outstanding |

All five are complete. Plan 5's animation is specified by [../motion-spec.md](../motion-spec.md),
supplied 2026-08-15. Two things are recorded as outstanding rather than claimed: the tray's
StatusNotifierItem export, and the CPU-contention measurement, both in
[../checklist.md](../checklist.md).
| [recordings-and-main-screen-redesign.md](recordings-and-main-screen-redesign.md) | The designs chosen in the two labs built into the real pages: radish accent only, model-written titles, the Recordings page as wide cards, and a main screen with header health chips, a details column and a pop-up for quick questions — then the labs removed | ✅ Complete (9 / 9) |
| [readme-overhaul.md](readme-overhaul.md) | The README brought up to date after the redesign: shorter, the features grouped by use, and five new screenshots of made-up talks read by a speech synthesiser | ✅ Complete (4 / 4) |
