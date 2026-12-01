---
section: Using Harness Maxxing
---
# Local models

The **Local models** page shows every AI model that runs on your own server, has a session install what is missing,
and gives you
**one address and API keys** to use them from anywhere your Harness is reachable: your laptop, your phone, n8n, a
script, another app. They are free to use, and nothing leaves your server.

Two kinds of local models:

- **served with an API key**: **text** models (chat, code, embeddings) and **image** models, whatever runs them
  ([Ollama](https://ollama.com), [LocalAI](https://localai.io), llama.cpp, LM Studio, vLLM...). Any app with your
  address and a key uses them;
- **used by Harness only**: the **voice** models (dictation with Whisper, reading aloud with Piper) that Harness runs
  for the mic, Telegram voice notes, Listen and the voice mode. They are not served with the key.

Local models are good for the small, repetitive jobs: translating, summarizing, sorting, extracting, embeddings, a
private chat, images for a draft. They do not replace Claude in your sessions.

## Turning it on

The page is off until you turn it on: **Settings -> Features -> Local models** (or `maxxing local-models enable`). It
then has its entry in the sidebar.

## The page

The list on the left of the page:

- **Overview**: this server (memory, processor, graphics card), the state of each kind (which engine serves it,
  number of models), the address, and where the voice models are set up;
- **Text**, **Images** (served with an API key);
- **Voice** (used by Harness only);
- **Address and keys**, **Servers**.

### Without a graphics card

Everything works on a server without a graphics card, more slowly: small text models (up to about 8B) answer at a usable
speed, and **an image takes several minutes**. A server with a graphics card (or a Mac with Apple Silicon, for text)
makes it a matter of seconds. The page says it where it matters.

## Installing: a session does it

The page reads; it never installs by itself. **Ask a session** (in the Text and Images tabs) opens a session draft in
the topic `system/harness`, with this server's memory, processor, graphics card and what was found, and a request
("Install a text model suited to this server", "Install image generation with a light model", or your own). Read it,
send it: Claude picks the engine and the model that suit the machine (usually Ollama for text, LocalAI for images on a
server without a graphics card), installs them closed to the internet, and checks that the page sees them. The bin
icon of a model opens a draft to remove it, the same way.

**Suggestions** (Text and Images tabs) lists a few models that suit each kind, with their download size and **Too big
for the memory** when this server cannot hold them; **Install** opens a draft that names the model (the session may
propose a newer version). Installed ones are marked **Installed**.

## Text

**Text models** lists every chat, code and embeddings model found: Ollama's (with their size, and **In memory** for
the ones loaded right now), and the ones of LocalAI, LM Studio, llama.cpp, vLLM or another machine (see **Servers**).

## Images

**Image models** lists every image model found. An image model is served when its engine answers like OpenAI
(`/v1/images/generations`): LocalAI does, for example. Once a model is there, the tab shows how to call it:

```bash
curl https://ui.example.com/api/local-models/v1/images/generations \
  -H "Authorization: Bearer $LOCAL_MODELS_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"model": "sd-1.5-ggml", "prompt": "a lighthouse at dawn", "size": "512x512"}'
```

## Voice

The voice models Harness runs for itself:

- **Dictation (Whisper)**: the models downloaded, the one chosen, the one in memory;
- **Reading aloud (Piper)**: the voices installed.

**Install** sets up what is missing; the engine, the model and the voices are chosen in **Settings -> Voice**. A voice
model found on one of your servers (LocalAI's Whisper, for example) is listed below them: that one is served with the
key like the others.

## Address and keys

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
`/v1/completions`, `/v1/responses`, `/v1/embeddings` and `/v1/images/generations`, streamed answers included.
Installing, downloading or removing a model is never possible with a key.

The default key is made when you turn the page on. **New key** makes another one, for one app or one person: it is
shown once, copy it then. **Revoke** stops only that key. Each key shows when it was last used.

## Servers

Ollama, and the OpenAI-compatible engines running on this server on their usual port (LocalAI, llama.cpp, LM Studio,
vLLM) are found by themselves. **Add a server** adds another machine or port by its OpenAI-compatible address (for example a computer with a graphics card on
your private network: `http://100.64.0.2:11434`).

## From the terminal

```
maxxing local-models status                      # models (text, image...), servers, address, keys
maxxing local-models key                         # the default key
maxxing local-models server add http://127.0.0.1:7860   # serve an engine on another port
```

See the [command reference](cli-reference).
