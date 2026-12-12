# Cohere Transcribe 2 as a Second Speech Engine

*Written 2026-12-12. Status: **✅ Complete (6 / 6)**, on branch `feature/cohere-transcribe`. Takes decision **D-090**.*

## 1. Introduction

Cohere released **Transcribe 2** (2B parameters) and **Transcribe 2 Nano** (450M) on
2026-12-07, Apache 2.0, at `CohereLabs/cohere-transcribe-2.0` and
`CohereLabs/cohere-transcribe-2.0-nano`. The owner asked whether the claim that they are faster
and more accurate than Whisper holds, and for both to be added as a **secondary** engine next to
faster-whisper, which stays the default.

The approach is to add one more backend behind Seam A (`services/asr/contract.py`) that runs both
models through **transcribe.cpp**, a ggml runtime with a Python binding on PyPI whose Linux wheel
ships CPU and Vulkan in one file. Nothing above the contract changes except what the contract
already lets a backend decline (prompt biasing, the no-speech probability). Step 1 measures the
models on this machine before any application code is written, because every published speed
figure that makes the "faster" claim comes from NVIDIA datacenter GPUs, not from a Radeon iGPU.

### What the claims hold up to (checked 2026-12-12)

Sources: both model cards, Cohere's blog post of 2026-12-07, and transcribe.cpp's
`docs/models/cohere-v2.md` and per-variant pages.

**Accuracy: true for the 2B. Mostly true for Nano.** Open ASR Leaderboard, average WER over nine
English sets (lower is better). These are the figures the model card reports.

| Model | Avg WER (9 sets) | Avg WER (7 public) | FLEURS, 14 languages |
|---|---|---|---|
| Transcribe 2 (2B) | **4.97** | **4.39** | **2.99** |
| Transcribe 2 Nano | 5.77 | 5.22 | 4.51 |
| whisper-large-v3-turbo | 5.65 | 4.96 | 4.58 |
| whisper-large-v3 | 8.24 | 7.84 | 5.31 |

- The 2B beats every Whisper model on every row, including far-field audio, long-form audio,
  accents and code-switching.
- Nano beats `large-v3`. It is **level with or slightly behind `large-v3-turbo`** on English, and
  level with it across languages. It is not "more accurate than Whisper" without qualification.
- This machine runs `small`, which is below both Cohere models. Both would be a clear step up
  from it.
- **Invented speech:** on HushBench (clips with no speech), the 2B produced text on 0.00% of clips
  and Nano on 0.61%. The previous Cohere model produced text on 48.71%. Whisper was not scored on
  that bench. D-019 exists because Whisper does invent speech on silence, so this is likely to
  matter here, but it is unmeasured against Whisper.

**Speed: true on NVIDIA servers. Unproven here, and the vendor numbers do not apply.** The card
gives a real-time factor (RTFx) of 8,718× for the 2B and 20,472× for Nano, against 1,211× for
turbo. Those figures are batched, on one H100 or H200, through vLLM or `fast-gpu-asr`. None of
that runs on a Radeon 8060S. The nearest published numbers for AMD hardware are transcribe.cpp's,
measured on a Ryzen 7 PRO 4750U (a much weaker chip than this one) with Q8_0 weights:

| Runtime on a 4750U | Nano | 2B |
|---|---|---|
| Vulkan (Radeon Renoir iGPU) | 30–32× | 9–10× |
| CPU, 8 cores | 17–21× | 4.6–5.6× |

For comparison, on this machine `deployment.md` records Whisper `small` at 26× on the CPU and
turbo at 33–40× on the GPU (the GPU row is marked unverified). Streaming costs about 18× the
batch work. A reasonable expectation:

- Nano will probably keep up live on this machine's GPU, and possibly on its 32-core CPU.
- The 2B will probably be slower than turbo, and may suit only the recorded and window batch pass.

Step 1 replaces these expectations with measurements.

**What it does not do:** no prompt or custom vocabulary, so this project's term biasing is off
with it. No diarization. Fourteen languages only (en, fr, de, it, es, pt, el, nl, pl, zh, ja, ko,
vi, ar). Language auto-detection is weaker on clips under 4 s, and through transcribe.cpp it does
not report which language it detected. Word timestamps are supported, at 10 ms resolution.

## 2. Gaps & Unanswered Questions

- **Which runtime.** *Decided: transcribe.cpp (`transcribe-cpp` on PyPI, MIT).* The alternatives,
  and why each was rejected:
  - *Transformers ≥ 5.27 with PyTorch:* needs a multi-gigabyte ROCm build of torch for gfx1151.
    `pyproject.toml` deliberately chose CTranslate2 to avoid torch.
  - *vLLM:* CUDA-first, and a server rather than a library.
  - *llama.cpp `llama-server`:* the `ggml-org` GGUFs say word timestamps are not converted.
    LocalAgreement and buffer trimming need word timestamps.
  - *Raw ONNX through the `onnxruntime` already installed:* we would have to write the mel
    frontend, the decode loop and the alignment ourselves.

  transcribe.cpp's port is checked numerically against the reference implementation. It has word
  timestamps and a Vulkan build that its CI runs on a real AMD GPU (`python-wheels.yml`, the
  "vulkan-hw" job on RADV Renoir). It needs no change to the ROCm wheel repair in D-025 or D-064.
- **Which weights.** *Assumption:* Q8_0 from `handy-computer/cohere-transcribe-2.0-nano-gguf`
  (528 MB) and `handy-computer/cohere-transcribe-2.0-gguf` (2.35 GB). transcribe.cpp publishes
  these repositories and checks their WER. Q4_K_M ran at the same speed on Vulkan with the same
  LibriSpeech WER, so it saves only disk. *precision* maps `int8` → Q8_0 and `float16` → F16, and
  does not offer `float32`.
- **Where the weights live.** *Assumption:* the Hugging Face cache, fetched with
  `huggingface_hub.hf_hub_download`, as faster-whisper already does. `huggingface_hub` is already
  installed (through faster-whisper). It is named in `pyproject.toml` because this code imports
  it directly, the same as `av` under D-078.
- **Whisper stays the default.** The owner asked for a *secondary* option. Step 5 records whether
  Nano measures well enough to recommend, but changing the default is a separate decision for the
  owner.
- **Verbatim or clean output.** The model can drop fillers itself (`transcript_style="clean"`).
  *Assumption:* add a setting `asr.transcript_style`, default `verbatim`, because the minute polish
  (D-018) already tidies text and a verbatim record is the safer raw transcript. **Should a
  dictation use `clean` and skip the language-model tidy (D-063, D-088) when this engine is
  selected?** It would remove the twenty-second stalls D-088 described, but it changes what a
  dictation produces. *Human intervention is needed to answer this question.*
- **A GPU shared with the local language model.** Both llama.cpp and this engine would use
  **Vulkan** on the same gfx1151 GPU, where D-072's faults were ROCm and Vulkan together.
  *Assumption:* keep the turn-taking in `services/gpu/turns.py` as it is (it already applies to any
  backend whose `runs_on` is `cuda`, see `isolated.py:314`), and keep process isolation on. Step 1
  runs the two at once on purpose to find out whether they fault.
- **No repetition stop.** transcribe.cpp stops a looping decode at 512 tokens with
  `OutputTruncated`, and the partial text is still readable. *Assumption:* treat the partial text
  as the result and let the engine's repetition guard handle it. Log it like a hallucination
  verdict.
- **Languages outside the fourteen.** *Assumption:* refuse at load time with a message that lists
  the fourteen languages and says Whisper covers the rest. Never fall back silently.
- **Download size.** 2.9 GB for both models. *Assumption:* download on first load, as faster-whisper
  does, and make the load notice give the size so a long first load is explained.

## 3. Hierarchical Step-by-Step Instructions

#### Step 1: Measure on this machine before building anything ✅

- **Locations:** a throwaway `uv` environment in the scratchpad, not the project's `.venv`.
  Audio: `data/audio/seminar-speech-real.wav` (real speech, no reference transcript) and the five
  `docs/assets/talks/*.txt` scripts voiced with `espeak-ng` as D-087 did (synthetic speech, with
  an exact reference). New script: `scripts/benchmark_cohere_spike.py`, kept only if Step 5 does
  not take it over.
- **Do:** install `transcribe-cpp`. Download the Nano and 2B Q8_0 GGUFs. Print the devices the
  binding lists, to confirm Vulkan finds the 8060S. Then measure, on the GPU and on the CPU:
  - batch real-time factor after a warm pass, each combination in its own subprocess (the two
    D-053 lessons);
  - WER against the talk scripts, and the same for Whisper `small` and `large-v3-turbo`;
  - output on 30 s of silence and room noise;
  - one run while llama.cpp is generating on Vulkan.
- **Rationale:** the "faster" claim is a datacenter number. Whether Nano keeps up live here, and
  whether the 2B is usable at all, decides how much of Steps 2–4 is worth doing. Go/no-go: Nano
  needs about **36× batch** to keep up live (18× streaming cost, with 2× headroom). Below that it
  is offered for the batch pass only. The 2B is offered live only if it also clears that bar.
- **Action:** Undergo the verification/tests/validation process for this phase. Once validated, push changes to GitHub stating: Cohere Engine (1 / 6) Complete: Measured Transcribe 2 and Nano on this machine's GPU and CPU against Whisper.

#### Step 2: The backend ✅

- **Locations:** new `web/backend/app/services/asr/cohere.py` with class
  `CohereTranscribeBackend` and functions `is_available` and `compute_support`.
  `services/asr/registry.py`: `_build_cohere`, `_cohere_info`, and
  `register("cohere-transcribe", …, isolate=True)`. `pyproject.toml`: add `transcribe-cpp` and
  `huggingface-hub`. `config/schema.py` `AsrConfig`: `transcript_style`.
- **Do:**
  - In `load`, resolve the model name and precision to a GGUF file, download it, and open a
    `transcribe_cpp.Model` and a session on Vulkan, or on the CPU when `device="cpu"`.
  - In `transcribe`, call `session.run(..., timestamps="word")`. Map `w.t0_ms` and `w.t1_ms` to
    `WordToken`, in seconds relative to the submitted array.
  - `no_speech_prob` is always `None`. Fill `avg_logprob` and per-word `confidence` only if the
    result carries token probabilities. Step 1 confirms whether it does, and nothing is
    fabricated.
  - Capabilities: `accepts_prompt=False`, `languages=` the fourteen, `max_audio_seconds=35.0`,
    `runs_on="cuda"` on the GPU (the contract's word for "a GPU").
- **Rationale:** the registry and the isolated worker already turn a backend id into a supervised
  process. One file and one registration add the engine without touching the streaming engine.
- **Action:** Undergo the verification/tests/validation process for this phase. Once validated, push changes to GitHub stating: Cohere Engine (2 / 6) Complete: Transcribe 2 and Nano run behind the speech-model contract through transcribe.cpp.

#### Step 3: Fit the pipeline around what it does not do ✅

- **Locations:** `services/streaming/engine.py` and `passthrough.py`. These already skip prompts
  when `accepts_prompt` is false, so the step only confirms it with a test.
  `services/asr/hallucination.py`: the path where `no_speech_prob is None`.
  `services/session/degradation.py`: the fallback ladder.
  `services/asr/isolated.py`: the CPU reload after three crashes, and the ROCm re-check, which is
  skipped for this backend. `services/asr/acceleration.py`: the ROCm int8 guard
  (`ROCM_INT8_SAFE_MODELS`) is Whisper-only.
- **Do:**
  - Add the ladder step `cohere-transcribe-2.0` → `cohere-transcribe-2.0-nano`.
  - Make the CPU fallback rebuild with `device="cpu"` for this backend.
  - Confirm the phrase-list tier still runs with no model verdict.
  - Map `OutputTruncated` to its partial result.
- **Rationale:** each of these assumes Whisper somewhere. A backend that declines a capability has
  to be handled by declining, not by sending a value nobody reads.
- **Action:** Undergo the verification/tests/validation process for this phase. Once validated, push changes to GitHub stating: Cohere Engine (3 / 6) Complete: Biasing, invented-speech filtering, fallback and crash recovery behave correctly with an engine that takes no prompt.

#### Step 4: Settings and the model list ✅

- **Locations:** `web/frontend/templates/partials/settings/asr.html`,
  `web/frontend/static/js/components/settings/asr.js`, `GET /api/asr/models` (shape unchanged:
  the engine arrives as one more entry).
- **Do:**
  - Engine notes, sizes, and which models keep up live (from Step 1).
  - The device is labelled "GPU", not "GPU (CUDA)", for this engine.
  - Hide or disable the term-biasing and rolling-prompt fields, with the reason, when the engine
    takes no prompt.
  - Add a Verbatim / Clean selector.
  - Make the first-load notice give the download size.
- **Rationale:** FE §7.2 lists every engine with what it can and cannot do. A biasing field that
  silently does nothing is the same kind of fault as D-055.
- **Action:** Undergo the verification/tests/validation process for this phase. Once validated, push changes to GitHub stating: Cohere Engine (4 / 6) Complete: The settings offer Transcribe 2 and Nano, and say what each can and cannot do.

#### Step 5: Measure through the application ✅

- **Locations:** `scripts/benchmark_asr.py`: add `--backend` and a reference-transcript WER column
  for the talk WAVs. An isolated instance on **:8412** with mock and scratch directories (never
  :8395).
- **Do:**
  - Run the harness across both engines.
  - Take live real-time factors and commit latency through a running session, and run one
    recorded and one window batch pass.
  - Run a dictation.
- **Rationale:** batch and live speeds differ by about 18×, and the defaults are chosen from data
  (D-053), not from the card.
- **Action:** Undergo the verification/tests/validation process for this phase. Once validated, push changes to GitHub stating: Cohere Engine (5 / 6) Complete: Transcribe 2 and Nano measured live and in batch on this machine.

#### Step 6: Documents ✅

- **Locations:**
  - `docs/documentation.md`: D-090, the Status row, and the Tech Stack row.
  - `docs/deployment.md`: a measured table next to Whisper's.
  - `docs/architecture.md`: Seam A's list of backends.
  - `docs/structure.md`: the new module.
  - `docs/workflow.md`: the benchmark flag.
  - `docs/api-contract.md`: only if the model entry gained a field.
  - `docs/checklist.md`: a new part with its items closed.
  - `docs/plans/README.md`: this plan marked complete.
  - `README.md`: one line naming the second engine.
- **Rationale:** the documents ship in the same change as the code they describe.
- **Action:** Undergo the verification/tests/validation process for this phase. Once validated, push changes to GitHub stating: Cohere Engine (6 / 6) Complete: Transcribe 2 is documented as a second engine with this machine's measurements.

## 3a. What happened (2026-12-12)

- **Step 1** found Nano at 154× real time on the GPU and the 2B at 59×, against Whisper turbo's 29×
  and `small`'s 24×, with the 2B the most accurate (1.0% WER on the scripted talks against turbo's
  1.8%). The owner suggested scoring the real recordings and dictations already on the machine; that
  showed several stored Whisper dictations had lost most of their speech. It also found the one input
  Nano mishandles: exact digital zeros, which it answers with a looping phrase. The owner asked for
  GPU testing only partway through, so Whisper was not measured on the CPU, and the Cohere CPU
  figures are recorded only as the crash-fallback speed.
- **Step 2–3** went as planned, plus a zero guard and dither, a warm pass inside `load()`, a
  cache-first weight lookup (no request to huggingface.co when the file is on disk), and a load
  message that says when it is downloading.
- **Step 4** hides Whisper-only fields for this engine rather than disabling them, using the
  existing `data-when` mechanism, with a sentence saying why.
- **Step 5** used `scripts/run_file_session.py` for the live figures (the start route no longer
  takes a file source) and the Recordings page's transcribe-on-approval for the in-app check, on an
  isolated server on :8412. Live, the 2B sustained 12× at 4.4% WER where turbo sustained 2.1× at
  15.3%. A first attempt at an in-app live session started on the microphone, because the start
  route defaults to it. It was stopped after 3.6 s and its files deleted unread.
- **Not done:** running beside a local language model on Vulkan (none was being served), and the
  owner's two decisions in checklist Part 16.

## 4. Deliverables Table

| Deliverable | Description | Location (File/Path) |
| --- | --- | --- |
| Measurement spike | Speed, WER and silence behaviour of both models on GPU and CPU against Whisper; go/no-go for live use | folded into `scripts/benchmark_asr.py` (`--backend`, `--reference`); the one-off spike that also scored the owner's own recordings stayed out of the repository, because it reads private data |
| Backend | The two models behind `AsrBackend` through transcribe.cpp | `web/backend/app/services/asr/cohere.py` |
| Registration | Engine id `cohere-transcribe`, models `cohere-transcribe-2.0-nano` and `cohere-transcribe-2.0`, isolated | `web/backend/app/services/asr/registry.py` |
| Configuration | `asr.transcript_style` (verbatim / clean) | `web/backend/app/config/schema.py` |
| Dependencies | `transcribe-cpp`, `huggingface-hub` as ordinary dependencies (D-023) | `pyproject.toml`, `uv.lock` |
| Fallback ladder | 2B steps down to Nano; repeated crashes reload on the CPU | `web/backend/app/services/session/degradation.py`, `services/asr/isolated.py` |
| Settings UI | Engine notes, GPU label, biasing disabled with its reason, Verbatim / Clean | `web/frontend/templates/partials/settings/asr.html`, `static/js/components/settings/asr.js` |
| Backend tests (no download) | A fake `transcribe_cpp` module: word mapping to relative seconds, precision → file, language refusal, unavailable reason, `OutputTruncated` partial result | `tests/transcription/test_cohere_backend.py` |
| Pipeline tests | No prompt is sent; the phrase list runs with `no_speech_prob=None`; ladder step; CPU fallback | `tests/transcription/test_asr_lifecycle.py`, `test_degradation.py`, `test_isolated_asr.py` |
| Real-model smoke test (opt-in) | One short WAV through Nano on CPU, behind a `--run-real-asr` flag like `live_llm` | `tests/transcription/test_cohere_real.py`, `pyproject.toml` marker |
| Benchmark extension | `--backend` and reference WER over the talk scripts | `scripts/benchmark_asr.py` |
| Documentation | D-090, measured tables, structure, checklist, plan index | `docs/` as listed in Step 6 |
