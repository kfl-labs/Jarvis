# Architecture

> Français : [ARCHITECTURE.fr.md](ARCHITECTURE.fr.md). Figures given as "≈" are orders of magnitude, not measurements; they are marked as such.

## 1. Overview

Jarvis is a **single local process** (Python standard library HTTP server, bound to `127.0.0.1:8765`) that serves a web UI and
orchestrates local models. Nothing leaves the machine except the web pages the user explicitly asks the browser module to open and
two optional free lookups (city geocoding and weather via Open-Meteo, IP geolocation only if the user asks for it).

```mermaid
flowchart LR
    U[User: voice or text<br/>in the browser UI] -->|HTTP + token| S[jarvis_chat.py<br/>127.0.0.1:8765]
    S --> I[French intent layer<br/>rules first, LLM only as fallback]
    I -->|chat| O[(Ollama<br/>qwen3:8b)]
    S -->|dictation| W[faster-whisper<br/>CUDA, CPU fallback]
    S --> M{{modules/}}
    M --> AW[Windows assistant<br/>UI Automation, permissioned files]
    M --> AC[Code workshop<br/>write, test, fix loop]
    M --> NV[Browser pilot]
    M --> SP[Photo + Retouch studios<br/>SDXL]
    M --> SA[Audio studio<br/>stem separation]
    M --> SV[Voice studio<br/>XTTS-v2 or Chatterbox]
    NV -.separate process.-> PW[Playwright / Chromium]
    SP -.separate process.-> PY1[diffusers + PyTorch]
    SV -.separate process.-> TTS[engines/voice_tts<br/>XTTS 127.0.0.1:8767<br/>Chatterbox 127.0.0.1:8768]
    SA -.separate process.-> AS[audio-separator]
    S --- CFG[jarvis_config.json<br/>never published]
```

## 2. Design decisions (and why)

| Decision | Reason |
|---|---|
| **One process, one file per module.** `jarvis_chat.py` loads every `modules/*.py` that exposes `MODULE` (id, name, icon, version) plus `body_html`, `script_js`, `handle`, `busy` and `self_test` (`init` / `shutdown` are optional). A module whose self-test fails is refused at load, never half-loaded. | A module can be added, removed or replaced without touching the others; each ships its own tests. |
| **Heavy engines run in their own virtual environment and process** (Chromium, SDXL, XTTS, Chatterbox, audio separation). | Dependency conflicts stay isolated, a crash cannot take Jarvis down, and the GPU is released when the process ends. |
| **Rules first, LLM second.** A French normalisation layer (homophones, conjugations, multi-order sentences, dictation errors) resolves most commands deterministically; the local LLM only classifies what the rules cannot. | Small local models are unreliable at routing; determinism is testable (≈ 670 automated tests) and fast. |
| **"When Jarvis does not know, it says so."** | A local assistant that guesses silently is worse than one that asks: unknown city → asks or reports the failure, never another city's weather; in reflection mode, it separates what it can do now, what would need something extra, and what is forbidden. |
| **Permissions by level, everything journaled.** | File access only in folders the user allowed; delete = recycle bin after confirmation; payments/banking blocked without exception; passwords never read or typed; captchas never solved. |
| **Every module declares its commercial-licence status** (`MODULE["licence"]`: components, each `oui` / `condition` / `non` / `inconnue`; `alternatives` when the components are choices). | The core shows one state per module (accepts / cannot / check box / unknown): a module that declares nothing is never shown as "accepts". The module itself enforces it (a refused engine is refused with a message, never replaced silently). State in `jarvis_licences.json`, readable at `GET /api/licences`. |

### Why modular: adapt and evolve without reinstalling

Modularity is a goal in itself: Jarvis should fit what each person needs and keep growing without a new installation.

* **Add a capability** = drop one file in `modules/` (picked up at the next start; the contract is documented at the top of the loader in `jarvis_chat.py`).
* **Replace one without restarting**: the *Reload* button swaps a module live, only when it has no job running. If the new version fails the contract or its self-test, it is refused and the old one stays active.
* **Safety net**: the last 5 healthy versions of each module are kept; if the current file is refused at startup, Jarvis reloads the latest healthy one automatically and says so (page and journal).
* **Failure stays local**: a refused or crashing module does not stop the others; heavy engines live in their own process.
* **Optional weight**: engines are separate installs (`install.ps1 -Voix`, `-Audio`, `-Photo`, `-Retouche`, `-Navigateur`), so the base stays light and a user installs only what they need.

Limits, stated plainly: today the modules are written by the author; there is no catalogue, signing or sandbox. A module is Python code running with the user's rights, and the self-test is a sanity check, not a security barrier: add only modules you trust.

## 3. GPU arbitration on a 12 GB card

The reference machine has a single RTX 3080 Ti (12 GB). The modules cooperate through a small context object handed to each module
(`ctx.unload_llm()`, `ctx.release_whisper()`):

```mermaid
sequenceDiagram
    participant User
    participant Jarvis
    participant Ollama
    participant Whisper
    participant Engine as Heavy engine (SDXL, XTTS…)
    User->>Jarvis: "make an image of …"
    Jarvis->>Ollama: keep_alive = 0 (unload qwen3:8b)
    Jarvis->>Whisper: release (dictation model dropped)
    Jarvis->>Engine: start process, run job
    Engine-->>Jarvis: result, process exits (VRAM freed)
    Note over Ollama,Whisper: reloaded automatically on the next chat or dictation
```

* The chat model stays loaded for a few minutes after the last message (`keep_alive`), then Ollama frees it.
* The voice engine unloads itself after 3 minutes of inactivity; the card is never kept busy at idle.
* Approximate VRAM budget on the reference card (≈, to be re-measured with `nvidia-smi`): chat model (qwen3:8b, 4-bit) ≈ 5–6 GB, dictation (Whisper medium, fp16) ≈ 1.5–2 GB, one SDXL job ≈ 8–10 GB. They do **not** fit together, hence the arbitration above.

### Hardware fit

* **Today (12 GB):** one heavy model at a time; the cost is a reload (seconds to tens of seconds) when switching between chat, dictation and image generation.
* **On a 16 GB card (for example an RTX 5080):** the chat model and dictation could stay resident while a smaller engine runs, and the larger Code-workshop models would need less CPU offloading. Everything stays CUDA, so no port is needed; RTX 50-series cards need CUDA 12.8+ builds of PyTorch (what `install.ps1` installs), and the dictation library must recognise the card or it falls back to the CPU. **Not yet tested on an RTX 50 card.** The arbitration code would simply find the unload step unnecessary in more cases; no redesign is needed, which is the point of keeping it explicit.
* **On a 32 GB card (for example a workstation-class AI card):** memory is the main bottleneck of this design, so this is where it gains most: the chat model, a larger code model (a 27–32B class model at 4-bit is roughly ≈ 17–20 GB, to be measured), dictation and one image or voice engine could be resident together, without reloads between tasks. The same arbitration code keeps working; it just triggers less often.
* **Not NVIDIA (honest status):** the CUDA-specific parts today are the dictation GPU path, the SDXL image engines and the GPU voice engine (PyTorch CUDA). The audio studio already offers a vendor-neutral DirectML engine. Running the other engines on a non-NVIDIA card (DirectML, ROCm or Vulkan back-ends) is **still to be done and untested** (an AMD port); Ollama's own AMD support should be checked for the exact card. Without an NVIDIA card, dictation falls back to the CPU (`int8`) and voice generation to its CPU engine, both slower but working; the SDXL image studios need CUDA.

## 4. Security model of the local server

* Bound to loopback only; requests must carry the expected `Host`, a same-origin `Origin`, `Sec-Fetch-*` headers consistent with a page of Jarvis itself, and a per-session `X-Jarvis-Token` generated at start-up. A web page on another site cannot drive Jarvis even though it runs in the same browser.
* The browser module reads only: no typing into forms, no clicks on buttons, no payment or banking, never a password. A second signal (the user-gesture flag reported by the browser protocol) is checked in addition to the request filter. **Known limit:** see README, "Known limits".
* `jarvis_config.json` (first name, city, paths) is never published; `config.example.json` shows its shape.
* Diagnostics stay local and private: the error journal (`jarvis_erreurs.jsonl`), the installer log (`jarvis_installation.log`) and the diagnostic report (`jarvis_rapport_diagnostic.txt`) are written next to Jarvis, never sent anywhere, and the report masks the home folder and user name. A module can expose two optional hooks, `installs()` (what it needs and whether it is there) and `journaux()` (its own logs), which the diagnostic reads.

## 5. Repository layout

```
jarvis_chat.py        server, UI, intent layer, dictation, module loader
jarvis_config.py      personal settings, data root, geocoding, location (standard library only)
jarvis_windows.py     Windows window control
modules/              one file per module (version, tests, HTTP handler, UI fragment)
engines/voice_tts/    XTTS-v2 service and Chatterbox service (one at a time), their requirement files
install.ps1           scripted install (base + optional engines), -Verifier checks only
start_jarvis.ps1      launcher (FFmpeg and CUDA libraries found, not hard-coded)
test_comprehension.py ≈ 670 automated tests (the browser tests use a real headless Chromium)
```
