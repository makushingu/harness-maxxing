---
name: maxxing-local-models
description: Install, show, add, remove or use the AI models that run on this server (the Local models page, `maxxing local-models`) - text, vision, search (embeddings, rerank), image, dictation and voice models served behind one address and API keys (Ollama, LocalAI, llama.cpp, any OpenAI-compatible engine you pick for the machine, and Harness's own Whisper and Piper). Use when the Local models page sends a request ("install a text model suited to this server", "install image generation", "install local dictation", "remove the local model X"), or the user asks for a local / free / private / offline model, Ollama, LocalAI, local image generation, LM Studio, llama.cpp, "an API key for my local models", "use my models from my laptop / n8n / phone", or a script, a cron or an agent that uses a local model.
---

# Local models

Docs: `docs/user/52-local-models.md` (Docs -> Local models).

- Off by default: `maxxing status` / `"local_models_feature"` in config.json. When off, say in one line that
  Settings -> Features -> Local models turns it on (or `maxxing local-models enable` if the user agrees).
- `maxxing local-models status` lists every model found with its kind (text, vision, embeddings, image, transcript,
  tts, video), the engines
  that serve them, the address and the keys. The page and the gateway only read: **installing an engine, adding or
  removing a model is your job**, with the engine's own tools. The page sends you the machine (memory, cores, graphics
  card) and what it found.

## Installing (requests from the page)

You pick the engine and the model that suit the machine. What the page sees, and so what it serves:
- **Ollama** on 127.0.0.1:11434 (its own API), and **any OpenAI-compatible server** (`GET /v1/models`) on
  127.0.0.1 ports 8080, 1234, 9931, 8000 or 8090. Another port or machine: `maxxing local-models server add URL`.
- The kind of a model comes from the capabilities the engine reports (LocalAI `GET /v1/models/capabilities`, Ollama
  `POST /api/show`), else from its name.
- Dictation and voice: Harness's own Whisper and Piper are listed as `harness/whisper-<size>` and `harness/piper`, and
  the gateway serves them on `/v1/audio/transcriptions` and `/v1/audio/speech`. An engine's own speech models
  (LocalAI's whisper, kokoro...) are relayed on the same paths.
- Images are served only through an OpenAI-style `POST /v1/images/generations` (LocalAI, stable-diffusion.cpp's
  `sd-server`...). ComfyUI or Automatic1111 alone are not served by the gateway.

Usual choices (check the facts on the engine's site first, they change):
- **Text**: Ollama (download its script `https://ollama.com/install.sh` to a file, read it, run it with `sh`;
  then `ollama pull <name>`). No graphics card:
  up to about 8B, and size the model to the memory (about 1.6x its download + 1 GB). Ollama serves 4,096 tokens of
  context by default: set `OLLAMA_CONTEXT_LENGTH` (for example 16384) in its service when a client needs more.
- **Vision** (reads images): Ollama, a model with the `vision` capability (`moondream`, `qwen2.5vl:3b`, `gemma3:4b`).
- **Search**: embeddings with Ollama (`nomic-embed-text`, `bge-m3` for many languages); a rerank model needs an
  engine with `/v1/rerank` (LocalAI, `bge-reranker-v2-m3`): the gateway does not relay rerank yet, say it.
- **Dictation**: Harness's own: `maxxing voice install small` (installs faster-whisper, downloads the model; `medium`
  is more accurate and slower, about 1.5 GB). To make Harness use it: `maxxing voice set --engine local --model small`,
  only if the user asks (it changes the mic and Telegram). Remove: `maxxing voice remove <model>`.
- **Voice** (reading aloud): Harness's own Piper: `maxxing voice tts-install` (French and English voices) or
  `maxxing voice tts-install <voice id>...` (an unknown id prints the list). Kokoro or another engine's voice: LocalAI.
- **Images**: LocalAI is the simplest on Linux without a graphics card (its install script checks the download; run it
  as a systemd service with `LOCALAI_ADDRESS=127.0.0.1:8080`, then install a model from its gallery:
  `POST /models/apply {"id": "localai@<name>"}`, follow `/models/jobs/<uuid>`). Light: `sd-1.5-ggml`; better:
  `flux.2-klein-4b`, `Z-Image-Turbo`. Without a graphics card an image takes minutes: say it before.
- Before a download of several GB, say the size and check the free disk (`df -h`).
- Removing: the engine's own command (`ollama rm`, LocalAI `POST /models/delete/<name>`).
- Done = the model appears in `maxxing local-models status`; then give the user a one-line `curl` through the
  gateway to try it.

Which voice models Harness itself uses (mic, Telegram, Listen) is set in Settings -> Voice (`maxxing voice set`).

## Using a model from code on this server

The default key is in the vault as `LOCAL_MODELS_API_KEY` (an env var in every session and job). The address on this
server is printed by `maxxing local-models url` (second line). OpenAI format:

```bash
curl "$(maxxing local-models url | sed -n 's/^on this server: //p')/chat/completions" \
  -H "Authorization: Bearer $LOCAL_MODELS_API_KEY" -H "Content-Type: application/json" \
  -d '{"model": "llama3.2:3b", "messages": [{"role": "user", "content": "Hello"}]}'
```

Anthropic format: base URL without `/v1`, key as `x-api-key`. Give another app or person its own key
(`maxxing local-models key new NAME`, shown once), never the default one.
What each model and each key used (requests, tokens, speed, errors): page Local models -> **Usage**
(`GET /api/local-models/usage`); a call straight to an engine's port is not counted there.

## Rules
- Never open an engine itself to the network (`OLLAMA_HOST=0.0.0.0`, LocalAI or llama.cpp on 0.0.0.0): they have no
  password. Keep it on 127.0.0.1; the address of Harness, with a key, is the way in.
- A local model is for small jobs (translate, summarize, sort, extract, embeddings, dictation), not a replacement for
  Claude.
