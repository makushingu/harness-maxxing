---
name: maxxing-local-models
description: Show, install, download or use the AI models that run on this server (Settings -> Local models, `maxxing local-models`) - Ollama and other OpenAI-compatible servers behind one address and API keys. Use when the user asks for a local / free / private / offline model, Ollama, LM Studio, llama.cpp, "an API key for my local models", "use my models from my laptop / n8n / phone", or wants a script, a cron or an agent to use a local model.
---

# Local models

Docs: `docs/user/40-local-models.md` (Docs -> Local models).

- Off by default: `maxxing status` / `"local_models_feature"` in config.json. When off, say in one line that
  Settings -> Features -> Local models turns it on (or `maxxing local-models enable` if the user agrees).
- `maxxing local-models status` lists Ollama, every model found (Ollama, LM Studio / llama.cpp / vLLM on this
  machine, servers added in Settings -> Local models -> Other servers), the address and the keys.
- Ollama missing: `maxxing local-models install` (Linux, root; else it prints the command). Download a model:
  `maxxing local-models pull NAME` (a name of ollama.com/library). Check the memory first: a server without a
  graphics card runs small models (up to about 8B) only.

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

## Rules
- Never open Ollama itself to the network (`OLLAMA_HOST=0.0.0.0`): it has no password. The address of Harness, with a
  key, is the way in.
- A local model is for small jobs (translate, summarize, sort, extract, embeddings), not a replacement for Claude.
