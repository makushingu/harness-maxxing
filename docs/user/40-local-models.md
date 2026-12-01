---
section: Using Harness Maxxing
---
# Local models

The AI models that run on your own server (with [Ollama](https://ollama.com), or LM Studio, llama.cpp, vLLM), behind
**one address and an API key** that work from anywhere your Harness is reachable: your laptop, your phone, n8n, a
script, another app. They are free to use, and nothing leaves your server.

They are good for the small, repetitive jobs: translating, summarizing, sorting, extracting, embeddings, a private
chat. They do not replace Claude in your sessions.

## Turning it on

It is off until you turn it on: **Settings -> Features -> Local models** (or **Settings -> Local models**, or
`maxxing local-models enable`). Everything else is in **Settings -> Local models**.

## The models

The page lists every model it finds on this server:

- **Ollama**: every model it has downloaded, with its size, and **In memory** for the ones loaded right now;
- **LM Studio, llama.cpp or vLLM** running on this server on their usual port: found by themselves;
- **another machine** you add under **Other servers**, by its OpenAI-compatible address (for example a computer with a
  graphics card on your private network: `http://100.64.0.2:11434`).

No Ollama yet? **Install Ollama** runs its official installer (Linux, when Harness runs as root); otherwise the page
shows the command to run. Ollama stays closed to the internet: only the address below, with one of your keys,
reaches it.

**Add a model** offers models that fit the memory of this server, or any name of the
[Ollama library](https://ollama.com/library) (`qwen3:14b`, `mistral-small`...). The download shows its progress; the
bin icon removes a model.

A server without a graphics card runs small models (up to about 8B) at a usable speed. Bigger models need a graphics
card, or a Mac with Apple Silicon.

## Using them from anywhere

**Use them from anywhere** shows:

- the **address**: `https://<your Harness>/api/local-models/v1` (it needs the public URL of Settings -> General;
  without it, the models answer only on this server);
- the **API key** (Show, Copy, New default key). It is also saved in **Settings -> Keys** as `LOCAL_MODELS_API_KEY`,
  so sessions, scheduled jobs and scripts on this server read it as `$LOCAL_MODELS_API_KEY`;
- an example to try it.

Any app that speaks the OpenAI API: base URL = the address, API key = the key, model = a name of the list.

```bash
curl https://ui.example.com/api/local-models/v1/chat/completions \
  -H "Authorization: Bearer $LOCAL_MODELS_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"model": "llama3.2:3b", "messages": [{"role": "user", "content": "Hello"}]}'
```

Apps that speak the Anthropic API: base URL = the address without `/v1`, the key as `x-api-key`.

What the address answers: the list of models (`GET /v1/models`), chat (`/v1/chat/completions`, `/v1/messages`),
`/v1/completions`, `/v1/responses` and `/v1/embeddings`, streamed answers included. Downloading or removing a model is
never possible with a key: only from this page, signed in.

## Keys

The default key is made when you turn the feature on. **New key** makes another one, for one app or one person: it is
shown once, copy it then. **Revoke** stops only that key. Each key shows when it was last used.

## From the terminal

```
maxxing local-models status        # Ollama, the models, the address, the keys
maxxing local-models key           # the default key
maxxing local-models pull qwen3:4b # download a model
```

See the [command reference](cli-reference).
