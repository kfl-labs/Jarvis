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

* **Drag and drop / paste in the chat** (files, screenshots, text) with a small chip under the input box to remove an item.
* **Documents:** text, Markdown, CSV, JSON, code, Word, Excel and PDFs with text; answer from the content (summary, key points, a precise question, errors). A document that is too long is cut with an explicit warning; scanned PDFs need OCR and are refused with a clear message for now.
* **Images and screenshots:** needs a local vision model (to be chosen and measured), added to the installer and checked against the memory budget of the card.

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
* **Voice studio:** try a single sentence before a long narration (check voice and pronunciation in seconds); read a long text or document chapter by chapter (one audio per chapter, redo only a failed one); manage the extracts of a voice.
* **Audio studio:** batch processing; a specialised voice-separation model for harder songs.
* **Retouch studio:** automatic cut-out and other practical tools.
* **Photo studio:** 4K output (today three formats) with a chat command, queued like other heavy jobs.
* **Code workshop:** installable as a module from the chat.
* **Interface:** Ctrl+K command search, a side panel, an option to start with Windows, appearance options.

## 7. Quality and understanding

* A post-filter that catches false claims from the language model ("done", "no duplicates found") before they are shown.
* A better understanding layer based on a small local model for what the rules do not recognise.
* Studio image-to-image and retouching from a real or generated image ("change the head").
* Bold the important numbers in more kinds of answers; keep the generated-image history across restarts.
* Study of larger mixture-of-experts language models, and of a CUDA engine for audio separation.

## 8. Installation and distribution

* Replay the voice, audio, photo and retouch installers on a clean machine.
* Other languages for the interface and the intent layer (today: French).
