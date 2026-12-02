# Jarvis — a fully local, modular voice & chat assistant for Windows 11

> French version: [README.fr.md](README.fr.md) · What comes next: [ROADMAP.md](ROADMAP.md) · Design: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)

Jarvis is an AI assistant that runs **entirely on your own PC**: no cloud API, no account, no key, no subscription.
You talk to it (voice or keyboard) in a local web page, and it can answer, search, open and arrange things on your computer,
write and test code, generate and retouch images, work on audio, read your mail and drive a browser, always with limits
you can inspect and a confirmation before anything risky.

## What you get

* **Chat and voice.** Local web interface on `127.0.0.1:8765`, language model served by [Ollama](https://ollama.com) (`qwen3:8b` by default),
  dictation with faster-whisper, replies read aloud. A French "dictation-tolerant" layer understands homophones, conjugations and
  several orders in one sentence (covered by about 1,700 automated tests).
* **Modules**, each one a single file in `modules/`, all commandable from the chat:
  * **Windows assistant** and **Screen**: find files in folders you allowed, tidy up, read and drive windows (place side by side, volume, control panels). A name misheard by dictation ("cubit torrent") that *sounds like* an open window or an installed app is offered back ("Is it qBittorrent?") and never acted on without your yes; the yes also remembers the name.
  * **Files**: sort a folder by type (with an undo), look for files by name.
  * **Map**: maps your fixed disks (read-only, file contents are never read), finds a folder from a vague name ("my images folder"),
    finds identical duplicates and removes the extra copies after a plan and your confirmation (to the Recycle Bin, byte-by-byte check first).
  * **Code workshop**: write, test and fix loop with local models.
  * **Photo studio** and **Retouch studio**: Stable Diffusion XL images and local retouching; the graphics card is freed after every job.
  * **Audio studio** and **Cutting workshop**: vocal/instrumental separation, song transcription, cut and normalise sound or video.
  * **Voice studio**: voice profiles and cloned voice, with **two engines to choose from** on the top line of the page: XTTS-v2 (non-commercial licence) or Chatterbox multilingual (MIT licence, commercial use possible, with an emotion panel for expressive voices such as cartoon characters). Only one runs at a time. Everything can also be asked in the chat ("switch the voice to Chatterbox", "put the voice in cartoon style", "more emotion", "expressiveness to 1.2", "voice language: English").
  * **Browser**: explores a site and guides you to a page, with permissions (Playwright / Chromium).
  * **Mails**: read, summarise, sort, archive, draft and send (after your check) with the Google and Microsoft mail accounts you connect yourself.
  * **Documents**: drag, paste (Ctrl+V) or attach (📎) text, Markdown, CSV, JSON, code, Word, Excel, PowerPoint, PDF files and images to the chat; Jarvis answers from their content, which is never stored in the conversation.
    Images are read by a small local vision model (`qwen3-vl:4b` through Ollama) that Jarvis downloads only after your OK; without it Jarvis says it cannot see the image instead of guessing.
* **Running tasks panel.** Everything working in the background (images, audio, map, code…) appears in one panel with a Stop button.
* **Commercial-licence badge in every module.** Next to each title Jarvis states in large letters whether the module can be used for commercial work ("Accepts commercial licences" / "Cannot be used under a commercial licence"). A module with several engines or models (Voice, Photo, Retouch, Code workshop, Documents) offers a **"Commercial licence" check box**: ticked, only the engines and models whose licence allows commercial use are used. A refused engine is never replaced silently, and a model whose licence Jarvis does not know is set aside until you declare it yourself (in the Photo studio list, or in the chat: "declare the model X commercial"). Everything can also be asked in the chat ("tick the commercial licence for the voice studio"). Your choice stays on your PC (`jarvis_licences.json`).
* **Safety by design.** Payments and banking are blocked without exception, passwords are never read or typed, captchas are never solved
  (Jarvis pauses and you do it), deletions go to the Recycle Bin after confirmation, nothing sensitive happens silently,
  and the graphics card is never kept busy while idle.
* **Honest by rule.** When Jarvis does not know, it says so instead of guessing.

## Requirements

* Windows 11, plan for at least 15 GB of free disk space for the base (several more GB for each optional studio), an internet connection for the installation. Downloads, models and temporary files stay on the disk that holds the Jarvis folder (or the one given by `-DataRoot`), and the installer checks the free space before each studio. The one exception is the language model, which Ollama stores in your Windows profile (about 5 GB).
* An **NVIDIA graphics card is recommended**. Developed on an RTX 3080 Ti (12 GB). With a small card (2 GB) everything installs and runs,
  but slowly: `qwen3:8b` (about 5 GB) does not fit and runs mostly on the processor. On a weak machine, pick a smaller model (see "Choosing a model").
* Nothing else to prepare: the installer brings Python 3.12 (through `winget`, built into Windows 11), Ollama and the models.

## Installation (about 15 minutes on the author's connection, mostly downloads)

1. Copy the project folder to your PC (a short path without special characters is best, for example `C:\Jarvis`).
2. **Double-click `Installer_Jarvis.bat`.** It first asks a few yes/no questions about the optional studios (voice, audio, photo, retouch; default: no, just press Enter), then runs on its own: wait until it says it is finished. Windows may show installer windows (Python, Ollama): let them finish.
   It installs, in 6 steps: Python and the base libraries, the dictation model, your data folder and settings, Ollama and the language model,
   the driven browser, and the **Jarvis** shortcut on the Desktop. If an NVIDIA card is detected, the CUDA libraries are added.
3. **Double-click the "Jarvis" shortcut.** A small window says Jarvis is starting (the first time can take up to a minute) and your browser opens on
   `http://127.0.0.1:8765`. Do not close that small window before the page opens.

The optional studios (voice, audio, photo, retouch) are heavy: the installer offers them at the start, and you can add them later. In PowerShell, from the project folder:

```powershell
powershell -ExecutionPolicy Bypass -File .\install.ps1 -Voix        # voice studio (XTTS-v2, non-commercial licence to accept)
powershell -ExecutionPolicy Bypass -File .\install.ps1 -Chatterbox # voice studio, second engine (MIT, commercial use possible; about 12 GB)
powershell -ExecutionPolicy Bypass -File .\install.ps1 -Audio       # audio studio
powershell -ExecutionPolicy Bypass -File .\install.ps1 -Photo       # image generation
powershell -ExecutionPolicy Bypass -File .\install.ps1 -Retouche    # retouching
powershell -ExecutionPolicy Bypass -File .\install.ps1 -Verifier    # changes nothing: reports what is ready
```

Other options: `-Tout` (everything), `-VoixGpu` / `-AudioGpu` (graphics-card engines), `-DataRoot "D:\Jarvis_data"` (where engines and data live;
default: the project's `data` folder), `-Raccourci`, `-Navigateur`, `-Cuda`, `-SansModele`, `-SansDictee`. Running the script again is safe.

## First steps

At the first launch, Jarvis starts by asking three setup questions (first name, Internet, city): answer them, or say "passer". Then try, by voice or text: "Quelle est la météo de Nantes ?", "Ouvre la calculatrice", "Liste-moi tous mes disques", "Génère-moi l'image d'un phare au coucher du soleil",
"Explore le site wikipedia.org". In reflection mode (say "Réfléchissons à une idée"), ask whether something is feasible: Jarvis separates
what it can do now, what would need something extra, and what is forbidden. The interface and the answers are in French.

## Configuration (no personal data in the code)

At its very first launch, Jarvis asks three questions itself in the chat: your first name, whether it may search the Internet on its own, and your city (for the weather).
"passer" skips a question, "plus tard" stops them all; they are asked only once. Afterwards each setting is changed by saying it: "appelle-moi <your name>",
"je ne m'appelle pas X, je m'appelle Y", "ma ville est Nantes", "coupe Internet" / "rallume Internet"; "configuration de départ" asks the questions again.
These settings live in `jarvis_config.json` (never published; `config.example.json` shows its shape). Other settings: `data_root` (data and engines folder), `model_dirs` (existing image-model folders, read in place)
and `search_roots` (folders the Windows assistant may search; default: your user folder). Weather works for any city; if Jarvis does not know where you are, it asks.

## Choosing a model

The language model is set in Jarvis' settings and served by Ollama. `qwen3:8b` is the tested default and needs a card with 8 GB or more to be comfortable.
On a smaller card or a laptop, a smaller Qwen3 model (for example `qwen3:4b` or `qwen3:1.7b`, installed with `ollama pull`) answers much faster, with less refined answers.

## Uninstalling

Deleting the Jarvis folder is not enough: a few things live outside it (the "Jarvis" shortcuts, the dictation and voice models in your user profile, the language model and Ollama,
and Python 3.12 / FFmpeg if the installer added them). **Double-click `Desinstaller_Jarvis.bat`**: it first lists what it finds with the sizes and removes nothing, then asks yes/no for each item
(Jarvis' own files: yes by default; shared software such as Ollama, Python and FFmpeg: no by default, other programs may use them), asks you to type `SUPPRIMER` to confirm, and finally removes the Jarvis folder itself when you close the window.
Deletions are permanent (no Recycle Bin). `Desinstaller_Jarvis.bat -Simulation` only shows the list; `Desinstaller_Jarvis.bat -Tout` answers yes to everything for a complete reset.

## Evaluate it in five minutes

1. Install it (see "Installation"), then run `install.ps1 -Verifier` to see what is ready.
2. Start Jarvis, open `http://127.0.0.1:8765` and try the examples in "First steps".
3. Optional, for developers: `python -m unittest test_comprehension` (about 17 minutes; the browser tests need Playwright + Chromium, installed by the installer),
   and `python test_installation_propre.py` (starts Jarvis in an empty folder and checks it behaves).

## Known limits

* **Hardware:** developed on one RTX 3080 Ti (12 GB). Other cards are untested (RTX 50 series needs CUDA 12.8+ builds). The GPU engines (dictation, SDXL images, voice)
  are CUDA-specific today; the audio studio also has a vendor-neutral DirectML engine. Without an NVIDIA card, dictation and voice fall back to the processor and the image studios are not usable.
  A test on a 2018-class laptop (GTX 960M, 2 GB) installed correctly but was very slow. Porting to AMD and other GPUs is future work (see [ROADMAP.md](ROADMAP.md)).
* **Installation:** the base installation and the browser were replayed on a clean laptop; the voice, audio, photo and retouch studios' installers have **not** been replayed on a clean machine yet. **Chatterbox** (V8.79) was tested in the project's automated tests with a simulated engine; its real installation (PyTorch 2.6.0 + model download) has **not** been run on a real Windows machine by the author when this version was published. The installer only marks the engine as installed after the model has really loaded, otherwise Jarvis keeps using XTTS. Graphics cards of the RTX 50 series are not supported by PyTorch 2.6.0: the installer then takes a recent PyTorch, untested.
* **Browser pilot:** a request fired by the previous page at the exact millisecond of a cross-site navigation can slip past the request filter (about 1 time in 12 in a stress test). Documented, journaled, covered by a second signal, not eliminated.
* **Map and duplicates:** files over 4 GiB are never removed by Jarvis (do it by hand); removal goes to the Recycle Bin and is restored from there. The real Windows behaviour of side-by-side windows and of the Recycle Bin call was tested with simulated calls on Linux and then used on one real PC: report anything odd.
* **Network lookups** (city search, IP estimate) and the Windows location service are covered by simulated tests, not exercised against the real services in the automated suite.
* **Language:** the intent layer targets dictated French commands; the interface and answers are French.
* **A module is Python code that runs with your rights:** add only modules you trust (see [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)).
* **Models keep their own licences:** XTTS-v2 is non-commercial (you accept it during the voice installation); Chatterbox is MIT (commercial use allowed; its audio carries an inaudible PerTh watermark that Jarvis does not remove). The licence of a *cloned voice* is a separate matter: you need the right to use the original voice. Check each model before any commercial use.
* **The commercial-licence information is a help, not legal advice:** the licence of each built-in engine was read from its licence text (Qwen3 Apache 2.0, Whisper MIT, Chatterbox MIT, XTTS-v2 non-commercial, Stable Diffusion XL CreativeML Open RAIL++-M with usage restrictions; the vocal-separation model's licence comes from secondary sources and is shown with a condition). Your own models are "unknown" until you declare them, and your declaration is yours: Jarvis does not verify it. A song, a voice or an image used as a starting point needs its own rights. The rule was tested with simulated engines and in a real headless Chromium; it had **not** been run on the author's Windows PC when this version was published.

## License

Jarvis is released under the **GNU GPL v3** (see [LICENSE](LICENSE)): you may use, modify and redistribute it, provided that modified versions you distribute stay under the same license, with their source.
Models and engines installed separately (Ollama, Whisper, SDXL, XTTS-v2…) keep their own licenses; XTTS-v2 is non-commercial, Chatterbox is MIT.
