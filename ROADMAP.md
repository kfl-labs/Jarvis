# Roadmap

> French version: [ROADMAP.fr.md](ROADMAP.fr.md). These are **directions, not promises**: nothing below is built unless it is marked as such,
> and the order can change. What exists today is described in [README.md](README.md); known limits are listed there too.

## 1. A deeper agentic Jarvis: modules that write and maintain themselves

The most important direction. AI models change every few weeks; a local assistant that is fixed in time ages quickly. The goal is for Jarvis to
**keep itself up to date by creating and improving its own modules**, with the user always in control.

What already exists and would be the foundation:
* every capability is one file in `modules/`, with a documented contract and a **self-test**;
* a new module version that fails its self-test is **refused**, and the last healthy versions are kept (automatic return to a healthy one);
* the **Code workshop** already runs a write, test, fix loop with local models;
* every action has a permission level and is journaled.

What would be built on top:
* **Write a module on request or on a need it detects** ("I cannot do that yet, shall I write a module for it?"): specification, code, tests, self-test, in a draft area that cannot touch the running modules.
* **Follow new models**: when asked (or with permission, on a schedule), look at what is new for the local runtime (new Ollama models, new speech, image or vision models),
  write or adapt the module that would use it, and **compare it with the current model on Jarvis' own test suite** before proposing any switch.
* **Human in the loop, always:** Jarvis shows what it wants to add or change (a readable difference), the tests it ran and their result, and waits for approval. It never installs, downloads a model or replaces a module silently;
  the previous version stays one click away.
* **Honest limits kept:** a module is Python code that runs with the user's rights; a self-test is a sanity check, not a security barrier. Signing, a catalogue of trusted modules and a stricter sandbox are part of this work.

Related agentic directions:
* **Learn a specific piece of software** (a CAD tool, a photo manager) by mapping its menus and buttons by name, read-only first, then drive it with plan, confirmation and verification as Jarvis already does for Windows. Good for classic Windows programs, partial for interfaces the program draws itself.
* **A capability card:** "Can you do this?" answered honestly: yes, not yet and what is missing, or forbidden.
* **Use the user's own browser sessions** (with permission) in addition to the driven browser, and site-by-site click permissions in the Browser pilot; anything sensitive (banking, payments, passwords) stays blocked.
* **Optional online models:** let the user plug their own API key for an online model, **off by default**, so Jarvis stays 100 % local and free unless the user decides otherwise.

## 2. Reading and understanding what you hand to Jarvis

**Built (V8.76 to V8.77), module `documents`:**
* **Drag and drop, paste (Ctrl+V) or the 📎 button** in the chat, with a small chip (and a thumbnail for images) above the input box to remove an item.
* **Documents:** text, Markdown, CSV, JSON, code, Word, Excel, PowerPoint and PDFs with text (the PDF reader `pypdf` is installed by `Installer_lecture_PDF.bat` or the installer); answer from the content (summary, key points, a precise question, errors). The file text is given to the model for that message only and never stored in the conversation. A document that is too long is cut with an explicit warning.
* **Images and screenshots:** read by a small **local vision model** through Ollama (`qwen3-vl:4b` by default, about 3.3 GB; `2b` and `8b` can be chosen). Jarvis downloads it **only after you say OK** ("install the vision model"), follows the download in the running-tasks panel and checks Ollama's list at the end before saying it is ready. The page shrinks big photos (1280 px) before sending. Without the model, Jarvis says it cannot see the image: it never guesses. A small model can be wrong: its description is given as such.

**Still to do:**
* **Scanned PDFs** need text recognition (OCR) and are refused with a clear message for now.
* **Search by content:** find and sort files on the whole disk from what is *inside* documents and images (text index, image descriptions), not only from names.
* Measure the vision model against the memory budget of small cards, and offer the right size at installation.

## 3. Better on modest machines

* Choose the language model **from the graphics-card memory at installation** (small card: smaller model, lighter dictation model), and say why.
* A minimum and a recommended configuration measured on real machines, written in the README.
* Show an approximate **percentage of progress** on each running task when the engine can provide one.

## 4. More hardware

* **Use the other computers of your network.** Jarvis would stay installed on **one main machine only**, the single entry point and the only one the user talks to. It could discover other PCs on the local network and,
  if one has a graphics card, **delegate heavy jobs to it** (images, audio, voice, a larger language model). A small "worker" program on those machines would only answer calls from the main one.
  Always under the control of the main user: the user chooses which machines may be used, sees what is sent where, and can stop any job; a load ceiling per card so that no card is ever saturated; jobs spread over the available cards;
  authenticated, local-network only. Optional idea: reach Jarvis from a phone through the main machine, protected by a PIN. Nothing is built today (Jarvis listens on a single PC on purpose).
* **Non-NVIDIA graphics cards:** port the GPU engines (dictation, SDXL images, voice) to AMD cards through DirectML, ROCm or Vulkan back-ends. Nothing is tested today.
* Support for the RTX 50 series (CUDA 12.8+ builds) once tested.

## 5. The computer map and files

* Refresh the map automatically (today: on request), include USB and network disks, and read the content of open Explorer windows.
* Find **visually similar** duplicates (the same photo resized), not only identical ones.
* Check the Recycle Bin capacity before large removals.
* A visual view of the map.

## 6. Improvements by module

* **Screen:** wait until a window or an element appears; drive the taskbar and the Windows search more reliably.
* **Commercial-licence badge in every module (a fixed rule for any new module).** Each module shows, in large letters next to its title, whether it can be used for commercial work. A module with a single case states it ("commercial licence allowed" or "not allowed"); a module with several engines or models offers a check box "Commercial licence": when ticked, only the engines and models that allow commercial use stay available. **Built in V8.80 for every module** (badge or check box next to each title, enforced in the Voice, Photo, Retouch, Code and Documents modules, declared by every module as `MODULE["licence"]`); a new module must declare its own before it ships.
* **Voice studio:** try a single sentence before a long narration (check voice and pronunciation in seconds); read a long text or document chapter by chapter (one audio per chapter, redo only a failed one); manage the extracts of a voice.
* **Audio studio:** batch processing; a specialised voice-separation model for harder songs.
* **Retouch studio:** automatic cut-out and other practical tools.
* **Photo studio:** 4K output (today three formats) with a chat command, queued like other heavy jobs.
* **Code workshop:** installable as a module from the chat.
* **Interface:** Ctrl+K command search, a side panel, an option to start with Windows, appearance options.

## 7. Quality and understanding

* **Built (V8.78): misheard names.** Names are compared by *sound* (French pronunciation) as well as by letters, so "qubitorent", "cubit torrent" or "QB torrent" all point to qBittorrent. A close sound is a hint, not proof: Jarvis asks "Is it this one?" and acts only after your yes, then remembers the name. Still to do: the same sound matching for files and folders, and for names heard by the voice engine in other languages.
* **Built (V8.81): error journal, diagnostic report and drag-and-drop.** Every module and installer now leaves a readable trace: failures of a generation or a processing job go into `jarvis_erreurs.jsonl`, the installers write `jarvis_installation.log`, and the question "what is installed?" (or "diagnostic report") lists what is really present — Ollama models, FFmpeg, engines, each module's own requirements — and writes `jarvis_rapport_diagnostic.txt` with the home folder and user name masked, so it can be pasted for help. Files dropped on the page go to the chat, or into the file field of the open module (with the accepted types checked). Installer logging and drop from the real Windows Explorer are tested in a simulated environment only; the first real run on Windows is the proof.
* **Built (V8.82): voices sorted by engine, carnet in Settings, useful phrases.** In Studio vocal, each voice now belongs to one engine (XTTS, non-commercial, or Chatterbox, commercial): choosing an engine shows only its voices, a voice of the wrong engine is never read silently, and "Copy to Chatterbox" makes a deliberate copy (commercial use only if the reference extracts are your own voice or rights-free). The word notebook moved out of Studio vocal into ⚙ Settings (it is a Jarvis setting, not a tool). A "🗝 Phrases" button lists the phrases that unlock something; it can be completed in `phrases_utiles.json`.
* **Built (V8.83): minimal operator support.** `MANUEL_OPERATEUR.md` tells the assistant which logs to read, in what order, and what never to do (read first, no silent repair, no personal data, backups and `cmp` on every delivery). The diagnostic report now reads logs written in the wrong encoding and files an old error in an inactive log as information, not as an alert. No remote control: that needs authentication and per-action confirmation first.
* **Built (V8.84): Music Studio 0.1.0.** Composes a song or an instrumental with ACE-Step 1.5 (MIT), locally on the NVIDIA card. One plain-language "Quality" menu: "Fast and reliable" (turbo + 0.6B planner), "Balanced" (turbo + 1.7B planner, to be tried on 12 GB), "Precise" (SFT, installed separately). The engine is started per song then stopped, and Qwen is unloaded first. Songs are temporary until saved. The installer announces the real download size, verifies models and the GPU, and writes a readable log. **Not yet verified on a real GPU**: the first real run happens on the user machine. Stable Audio 3.0 (community licence) is still to come, shown as a "condition".
* **Built (V8.85): Music Studio 0.2.0.** Two independent areas: style (genre presets as English keywords, "Help write the style" through Qwen, artist/band field) and lyrics ("Help write the lyrics" turns Couplet / Refrain / Pont into [Verse] / [Chorus] / [Bridge] without touching the words). A "let the engine's AI rewrite my style" checkbox (checked = as before). Help sheet and a duration hint (90 s or more for a chorus). Modes with an incomplete download are detected (weights file present, minimum size, no `.incomplete` leftovers) and the installers resume an interrupted download. Only techno, rap and metal are shown as validated by a real trial. **Not yet verified**: how well the male voice and the chorus are followed with the new tags; audio reference (Cover) is still to do.
* **Built (V8.85.1): Music Studio 0.2.1.** Saved songs can be renamed inside Jarvis: a "Song name" field (prefilled with the style and the date) when saving, and a ✏ Rename button in the list. Windows-safe names, never an overwrite, never a path.
* **Built (V8.86.0): Music Studio 0.3.0.** (1) 🗑 Delete on saved songs, with an inline Yes/No (no browser dialog): the file is moved to a `corbeille` folder, never destroyed. (2) Two "Singing style" menus (verses / choruses: raspy, aggressive, powerful, anthemic, whispered, spoken word, falsetto, soft) applied by the lyrics helper to section tags that have no qualifier (`[Verse 1 - raspy vocal]`, `[Chorus - aggressive]`); metal and rap presets fill them and show the exact final form. (3) Chat/voice: "compose me a song…", "send the text to the Music Studio" now reach the module before Qwen (which used to invent a generation); the module only fills the fields, nothing starts by itself. "Write me a song" (the lyrics) stays with Qwen.
* **Built (V8.86.1): Music Studio 0.4.0.** The chat now holds a short dialogue: after "compose me a song…" the Studio opens and fills what it understood, then Jarvis asks, one at a time, what is missing (lyrics or instrumental, voice, duration, quality; "as usual" accepts the defaults), writes a recap and launches only after a "yes" given right after the recap (any other message in between cancels it; 5 minutes max). Qwen can write the lyrics on request. Every saved song gets a common result card (`<name>.json`: type, tool, request, seed, parent) that follows the song when renamed or deleted, so other tools can reuse it later.
* **Built (V8.86.2): Copy button.** Every Jarvis reply now has a 📋 Copy button next to "Read aloud": it copies the whole text of the reply (even when folded), without the bold marks, words untouched. If the browser refuses clipboard access, the button says so and never claims it copied.
* **Built (V8.86.3): Hardware diagnostic (Windows Assistant 0.9.0).** "Run a hardware diagnostic" / "which physical disks do I have?" lists the physical drives (exact brand and model, SSD NVMe / SSD / hard disk, capacity, health reported by Windows, drive letters), the graphics card, processor and memory. Read-only, no administrator rights; the serial number is masked (last 4 characters only); anything Windows does not return is written "not available", never guessed.
* **Built (V8.86.4): Hardware report, readable (Windows Assistant 0.9.1).** One bold title per component, alone on its line, details below: physical disks (one line each), graphics card (model, memory, driver and date), processor (cores, threads, GHz), memory (total, then one line per module with maker, part number, speed, slot), motherboard (maker, model, BIOS version and date) and Windows (version, build). The memory total is now correct (32 GB, binary units, instead of 34). The report is never folded in the chat.
* A post-filter that catches false claims from the language model ("done", "no duplicates found") before they are shown.
* A better understanding layer based on a small local model for what the rules do not recognise.
* Studio image-to-image and retouching from a real or generated image ("change the head").
* Bold the important numbers in more kinds of answers; keep the generated-image history across restarts.
* Study of larger mixture-of-experts language models, and of a CUDA engine for audio separation.

## 8. Installation and distribution

* Replay the voice, audio, photo and retouch installers on a clean machine.
* Other languages for the interface and the intent layer (today: French).
