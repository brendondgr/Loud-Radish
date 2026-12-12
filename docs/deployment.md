# Deployment

*Last updated: 2026-08-15 (Phase 14 — final documentation pass)*

> **This application is not deployed.** It runs on the machine of the person using it, and that is
> the design, not a stage before hosting. This file describes installing and running it there.

Until Phase 14 this file described environments, build artifacts, and an `npm run build` step for a
frontend that does not exist. None of that applied: Decision D-011 removed the Node toolchain, and
Decision D-010 removed the upload-and-poll service model that a hosted deployment would have served.

## Why it is local

The application listens to a room and writes down what is said in it. Three consequences follow, and
together they rule hosting out rather than merely making it unattractive.

**Audio would have to leave the room.** A hosted version means streaming a private meeting to
someone else's machine. With a local speech model and a local language model, nothing leaves at all,
and the header says so at a glance.

**There is no authentication model.** Not an omission — a deliberate consequence of being
single-user and loopback-bound. Adding hosting means adding accounts, sessions, and access control
to a transcript store that currently, correctly, assumes one person.

**Latency is the product.** The commit policy is tuned around inference latency measured in
hundreds of milliseconds. A network hop between capture and inference changes what the whole
streaming engine is solving for.

The server binds to `127.0.0.1` for these reasons. `app.py` warns when `--host` is set to anything
else, because anything that can reach that port can read the transcript of a private room.

## Installing

Requires Python 3.11+ and [`uv`](https://docs.astral.sh/uv/). No Node toolchain, no build step.

```bash
uv sync
```

That gives a working application with a scripted mock speech model — enough to see the interface
work. For real use:

```bash
uv sync
```

**There are no optional groups** — D-023 removed them, because a second install step nobody runs is
a feature nobody has. `uv sync` installs everything: real transcription (`faster-whisper`),
microphone and loopback capture (`sounddevice`), the neural voice detector (`onnxruntime`, with the
model itself carried inside `faster-whisper`), and the OS credential store (`keyring`).

This table described those groups long after they stopped existing, and one of its rows was actively
harmful: the Silero detector's own error message told users to install a `vad-silero` group that was
not there, so following the instruction could not help. See D-052.

Everything the extras enable is then selectable **inside the application** — Settings → Audio for
the device, Settings → Transcription for the model. Nothing needs a config file edited by hand.

## Running

```bash
uv run app.py
```

Then open <http://127.0.0.1:8395>. Flags: `--port`, `--host`, `--reload`, `--open`, `--log-level`.

The launcher checks the port is free and names the remedy if it is not, creates `data/` and `logs/`,
loads `.env` without overriding real environment variables, and reports which extras are installed
so a missing capability is visible at startup rather than as a confusing failure later.

## What ends up on disk

| Path | Holds | Notes |
|---|---|---|
| `data/loud-radish-config.json` | Settings saved from the interface | Never contains credentials. A pre-rename `transcriber-config.json` is adopted by rename on first start (D-038) |
| `data/sessions/*.db` | One SQLite file per session | Transcript, summaries, glossary, conversation |
| `data/audio/` | Recordings uploaded through Settings → Audio | Only what you put there |
| `logs/` | Application logs | Never transcript content (BE §18) |
| `~/.cache/huggingface/` | Whisper model weights | Downloaded once, ~75 MB to 3 GB by model |

Audio is **not** retained by default. **Nothing is deleted automatically** — sessions are kept until
you delete them, from the `/sessions` page or by removing the file. There was a
`storage.retention_days` setting here that appeared to set an expiry and was read by no code at all;
it is gone rather than implemented, because deleting somebody's recordings on a timer is not
something this should do quietly (D-055). To clear out sessions holding no transcript and no
recording, `scripts/prune_empty_sessions.py` reports what it would remove and deletes only with
`--apply`.

## Backing up

A session is one self-contained SQLite file. Copying `data/sessions/` copies everything: transcript,
timestamps, summaries, glossary, and the conversation about it. There is no external state, no
database server, and nothing to restore in a particular order.

## Hardware

The one number that matters is the **real-time factor** — how fast the model transcribes relative to
the speech arriving. Below 1.0 the pipeline falls behind and will not catch up, which the status bar
says in words as well as colour.

### Two different real-time factors

Batch and streaming figures are not comparable, and confusing them will lead you to pick a model
that cannot keep up.

**Batch** transcribes each second of audio once. **Streaming** re-runs inference over an overlapping
buffer on every step, because that is what LocalAgreement needs in order to know which words two
consecutive passes agree on. Measured here, that costs roughly **18× the batch work**: `small` on
CPU transcribes a clip at 26× real time but sustains only 1.5× through the live pipeline.

So: divide a published batch figure by about 18 to guess whether a model will keep up live.

### Measured on this project's development machine

AMD Ryzen AI Max+ 395 (32 cores) with a Radeon 8060S iGPU, on a 25-second clip.

> **The GPU rows below could not be reproduced in September 2026**, with the ROCm build of
> CTranslate2 current at that date. Re-measured with `scripts/benchmark_asr.py`, each combination
> in its own process and after a warm pass, the GPU gave results that were not merely slower but
> *incoherent*: `large-v3-turbo` at float16 returned **99 words for a 54-word clip**, `base` at
> float16 returned **none**, and `small` at int8 aborted the process with a GPU memory fault
> (D-053). The CPU rows reproduce closely and repeatedly — `base` at int8 measured 37.2×, 37.9×,
> 38.9× and 40.2× on four separate runs.
>
> The figures are kept rather than deleted because they were honestly measured at the time and the
> hardware has not changed; what has changed is somewhere in the ROCm stack. Treat the GPU column
> as unverified until someone reproduces it.



| Model | CPU `int8` batch | GPU `float16` batch | Live, through the pipeline |
|---|---|---|---|
| `small` | 26.4× | 40.7× | 1.5× (CPU, measured) |
| `large-v3-turbo` | 11.0× | **40.2×** | **2.6× (GPU, measured)** |
| `large-v3` | — | 10.3× | ~0.6× estimated — will not keep up |

The live figures for `small`/CPU and `large-v3-turbo`/GPU were measured through the running
application, not derived. `large-v3` is an estimate from its batch figure and the ~18× ratio, and is
marked as one.

`large-v3-turbo` is the interesting row. It is a distilled `large-v3` with four decoder layers
instead of thirty-two, and on a GPU it runs at the speed of `small` while being a large-class model.
Live, it sustains 2.6× with commit latency around 1.2 s — comfortably ahead of a speaker, and 1.7×
the headroom of `small` on the CPU while being a far better model. It is the right default for
anyone with a GPU, and the fallback ladder steps through it rather than through `medium`, which it
beats on both speed and accuracy.

On CPU only, `small` remains the right choice: turbo's 11× batch works out to well under real time
once the streaming overhead is applied.

### The second engine: Cohere Transcribe 2 (D-090)

Measured 2026-12-12 on the same machine, **on the GPU**, each combination in its own process after
a warm pass, through transcribe.cpp 0.6.0 on Vulkan (Cohere) and the ROCm build of CTranslate2
(Whisper, `beam_size=1`, word timestamps on, its own silence filter off so both engines see the same
audio). Three kinds of audio:

- **Five scripted talks** (`docs/assets/talks/`, 13 minutes, read by `espeak-ng`). The only audio
  here with an exact reference, so the only column that is a true word error rate. The speech is
  synthetic and clean, so it flatters every model.
- **50 real dictations and 9 real recordings** (83 minutes) from this machine's `data/`. No
  reference exists, so each engine is scored against a fresh `large-v3-turbo` pass. That
  measures *disagreement*, not error: turbo is the yardstick only because it is the strongest
  Whisper. Fillers ("uh", "um") and stutters are dropped first, because Cohere's verbatim style
  keeps them and Whisper's does not.
- **30 s of digital silence and 30 s of quiet room noise.**

| Engine and model | Precision | Batch speed, talks / real audio | WER, scripted talks | Disagreement with turbo, dictations / recordings | Words on silence / noise |
|---|---|---|---|---|---|
| Cohere `cohere-transcribe-2.0-nano` | Q8_0 (`int8`) | **154× / 187–193×** | 2.9% | 12.8% / 13.6% | 0 / 0 (165 before the zero guard) |
| Cohere `cohere-transcribe-2.0-nano` | F16 (`float16`) | 127× / 154–165× | 2.9% | 12.8% / 13.6% | 0 / 0 |
| Cohere `cohere-transcribe-2.0` (2B) | Q8_0 (`int8`) | 59× / 68–69× | **1.0%** | 12.5% / 12.8% | 0 / 0 |
| Whisper `large-v3-turbo` | `float16` | 29× / 18–20× | 1.8% | — | 2 / 2 |
| Whisper `small` | `float16` | 24× / 24–33× | 2.8% | 14.1% / 21.0% | 1 / 0 |

What the rows support:

- **Nano is five to eight times faster than any Whisper here**, at `small`'s accuracy on clean speech
  and closer to turbo than `small` is on real speech. Q8_0 is faster than F16 on this iGPU and
  scores identically, so `int8` is the precision to use.
- **The 2B is the most accurate engine measured** (1.0% against turbo's 1.8% on the talks) and still
  two to three times faster than turbo. Where it and turbo disagree on the real seminars, a sample
  read by eye favours the 2B on technical words: "buffer atoms" for turbo's "buffer items",
  "exchange coefficient" for "exchange position", "hence the idea" for "hence the island".
- **The stored Whisper dictations had lost speech.** In several, the saved raw text was the first
  few words of a 20–100 s dictation ("Okay, so when it's"); both Cohere models transcribed all of
  it. That is why disagreement with the stored text is not reported: it measures Whisper's
  dropouts as much as anything.
- **Exact zeros are the one input Nano mishandles**: it loops "I'm gonna go ahead and do this." to
  its decode budget. Noise as quiet as 1e-6 returns nothing. The backend answers an all-zero buffer
  itself and dithers the rest at about -100 dBFS; the 2B does not have the fault.
- **Numbers are written as spoken.** Cohere has no inverse text normalisation: a dictated "128"
  came back as "one twenty eight", though a talk's "$400" came back as "$400".

**Live, through the streaming pipeline** (`scripts/run_file_session.py` at real time, the isolated
worker, LocalAgreement-2, the invented-speech filter; Whisper with its own silence filter and
rolling prompt on, as the application runs it). Two clips: the lighthouse talk (2 min, scripted, so
WER is exact) and the first 150 s of a real seminar recording.

| Engine and model | Live speed, talk / seminar | Commit latency, median (p95) | WER live, talk |
|---|---|---|---|
| Cohere Nano | **21.6× / 26.8×** | 1.30 s (5.12 s) / 1.05 s (1.49 s) | 10.6% |
| Cohere 2B | 11.9× / 12.2× | 1.05 s (1.73 s) / 1.08 s (1.70 s) | **4.4%** |
| Whisper `large-v3-turbo` | 2.1× / 1.9× | 1.34 s (3.14 s) / 1.26 s (3.13 s) | 15.3% |

Streaming costs every engine accuracy, because each pass sees a short buffer without the sentence
around it ("Fresnel" heard as "threshold"). It costs Cohere less than Whisper: the 2B live is more
accurate than turbo live by a factor of three and five to six times faster, with commit latency
under 1.1 s. Both Cohere models keep up live with ample room; turbo's headroom is about 2×.

The CPU is a fallback only (D-071 reloads the model there after repeated GPU faults). Measured once
for that purpose: Nano 47–51×, the 2B 14–15×.

## GPU acceleration on AMD (ROCm)

`faster-whisper` uses CTranslate2, which added AMD support in **v4.7.0**. The wheel on PyPI is
CPU-and-CUDA; the ROCm build is attached to each GitHub release as `rocm-python-wheels-Linux.zip`.
No fork, no source build, and `HSA_OVERRIDE_GFX_VERSION` is not needed.

Verified on this machine — Fedora 44, kernel 7.1, ROCm 7.1.1 from Fedora's own repositories,
Radeon 8060S (gfx1151), Python 3.14:

```bash
# 1. The two ROCm runtime libraries the wheel needs that a base ROCm install does not pull in.
sudo dnf install hiprand rocrand

# 2. The ROCm build of CTranslate2, matching the version already pinned in pyproject.toml.
curl -LO https://github.com/OpenNMT/CTranslate2/releases/download/v4.8.1/rocm-python-wheels-Linux.zip
# The trailing dash after the second tag is not optional: `cp314-cp314*` also matches the
# free-threaded `cp314t` wheel, and uv refuses two conflicting URLs for one package.
unzip -j rocm-python-wheels-Linux.zip '*cp314-cp314-manylinux*x86_64.whl'
uv pip install --reinstall ./ctranslate2-4.8.1-cp314-cp314-manylinux*.whl
```

Then set **Run on** to `GPU (CUDA)` and **Precision** to `float16` in Settings → Transcription. The
label says CUDA because CTranslate2 reports ROCm through the same API; it is your Radeon.

Wheels ship for cp39 through cp314 including free-threaded 3.14t. Substitute your own Python tag.

Two caveats worth knowing before committing to this:

- **It replaces the CPU/CUDA build.** The same package name provides both, so installing the ROCm
  wheel means that environment no longer has a CUDA build. On a machine with only an AMD GPU that
  costs nothing.
- **`uv run app.py` puts the PyPI wheel back — on every launch.** `pyproject.toml` names
  `ctranslate2` without knowing which build you want, and `uv run` synchronises against the lockfile
  before any of this repository's code executes. So the command that starts the application is the
  command that removes its GPU support. It is not a `uv sync` you can avoid; it is every start.

  **Keep the wheel in `data/wheels/` and the launcher undoes it for you**, printing one line when it
  does:

  ```
  Restored the ROCm build of CTranslate2 from ctranslate2-4.8.1-cp314-…whl (uv had replaced it).
  ```

  It fires only when the machine has an AMD GPU, a wheel matching the installed CTranslate2 and this
  interpreter is on disk, and the installed build did not come from that wheel — read from the
  installer's own `direct_url.json`, so it costs one small file read and cannot loop. Set
  `TRANSCRIBER_NO_GPU_REPAIR=1` to leave the environment exactly as the lockfile describes it.

  With no kept wheel, the banner prints the three download steps instead, ending with a `mv` into
  `data/wheels/` so that every launch after it is automatic.

### What it is worth

Measured here on `large-v3-turbo`, 25 s of real speech, identical transcripts on every row:

| Device | Precision | Real time |
| --- | --- | --- |
| Radeon 8060S | `float16` | 33× |
| Radeon 8060S | `int8_float16` | 35× |
| Radeon 8060S | `int8` | 35× |
| CPU | `int8` | 8.3× |

The GPU is worth roughly 4× over the CPU. **Precision is not worth choosing between** on this iGPU —
the three rows are within run-to-run noise of each other, so `int8` costs nothing and `float16`
buys nothing. On a discrete card with real tensor cores the gap would be larger; do not carry these
numbers there.

### Startup tells you where you stand

`app.py` checks all three requirements at startup and prints what is missing along with the exact
commands, with your Python tag and CTranslate2 version filled in. The same report is on
`GET /api/health` under `acceleration`. It never imports the GPU stack to find out, so a broken
ROCm install cannot stop the application starting.

### The container option

A ROCm PyTorch container — such as one built from TheRock's `rocm-sdk` wheels — can run
`faster-whisper` too, and every library the ROCm CTranslate2 needs is present inside one. It needs
one extra step: those wheels put the runtime under `site-packages/_rocm_sdk_*/lib`, and CTranslate2
has no RPATH pointing there, so the directories must be on `LD_LIBRARY_PATH`. PyTorch works without
this because it carries its own RPATH, which makes the failure look like a missing install when it
is a missing path.

It is the harder option for *this* application regardless. The transcriber needs the microphone, so
containerising it means passing `/dev/snd` through as well as the GPU, the port, and the data
directory — whereas on the host the whole thing is two packages and a wheel. A container earns its
keep when the alternative is a PyTorch-based ASR backend, not here.

That second backend now exists, though not as `whisper.cpp`: **Cohere Transcribe 2** runs on
transcribe.cpp's Vulkan build with no ROCm at all (D-090, measured above).

If ROCm proves troublesome, `whisper.cpp` with its Vulkan backend is the fallback: it runs on the
same iGPU through RADV with no ROCm at all, at the cost of writing a second ASR backend against
Seam A — which is exactly the seam that exists to make that a contained change.

## If it is ever packaged

Whether this stays a browser-plus-local-server application or is wrapped in a desktop shell
(Tauri, Electron, Qt) is still open — see `docs/checklist.md`. Nothing here forecloses it: the
backend is a single ASGI application, the frontend is static files with no build step, and the two
communicate over HTTP and one WebSocket. A shell would embed the server and point a webview at it.


## Starting with your desktop session (Plan 5)

```bash
uv run scripts/install_autostart.py
```

Writes and enables a **systemd user unit** at `~/.config/systemd/user/loud-radish.service`. A user
unit rather than an XDG autostart entry because it starts with the *session*, restarts on failure,
and is inspectable:

```bash
systemctl --user status loud-radish.service
```

```bash
journalctl --user -u loud-radish.service -f
```

The unit runs `uv run app.py --no-takeover`. That flag is deliberate and is the one thing worth
understanding here: the launcher's default is to stop an older instance and take the port, which is
right at a terminal and wrong under a supervisor — systemd restarting a unit that then kills the
instance systemd is already tracking is a loop. Under the unit, a port already in use means the
service fails and lets systemd decide.

Removing it leaves nothing behind:

```bash
uv run scripts/install_autostart.py --uninstall
```

**Verified on this machine**: installs and starts, serves on 8395, comes back within seconds of the
process being killed, refuses cleanly when something else already holds the port, and uninstalls
with the unit file gone and the service reported `not-found`.

On a desktop without systemd, put `scripts/loud-radish.desktop.in` into `~/.config/autostart/`
after replacing its paths — it opens the interface rather than starting the server, so the server
would need its own arrangement.
