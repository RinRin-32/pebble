# Voice mode

A spoken conversation with any interactive session: press the round waveform button beside the message box, talk, and the reply is read aloud as it is written. It is the same session as the typed chat, with the same tools, approvals and history.

## Set it up

Voice mode appears once both speech roles are set in **Models → Roles**:

- **Speech-to-text**: a transcription model, or a chat model that accepts audio (`supports_audio_input`).
- **Text-to-speech**: any model behind the OpenAI `/v1/audio/speech` protocol that can return 24 kHz `pcm`. The bundled CPU server, [`pebble/deploy/voice-tts`](../pebble/deploy/voice-tts/README.md), covers English, French, German, Spanish, Italian, Portuguese, Dutch and Japanese.

Browsers allow the microphone only over HTTPS or on `localhost`.

## Using it

- Talk normally; it answers after a short silence.
- Talk over a reply, or tap the circle, to interrupt it. The reply pauses at once and is dropped when words are recognised, so a cough does not lose it.
- **Show chat** shrinks voice mode to a bar. This happens by itself when a tool needs your approval.
- Escape or the X button ends it.

## How it works

One WebSocket, `/v1/api/workstreams/{ws_id}/voice` on the node, relayed by the console at `/node/{node_id}/v1/api/workstreams/{ws_id}/voice`.

| Direction | Message | Meaning |
|---|---|---|
| up | binary | one recorded utterance (WAV) |
| up | `interrupt` | stop speaking this reply |
| down | `ready` | connected; carries `sample_rate` |
| down | `transcript`, `no_speech` | what was heard |
| down | `caption`, then binary | a sentence and its audio (mono s16le) |
| down | `state`, `approval` | what the session is doing |
| down | `stopped` | audio after this belongs to a new reply |
| down | `no_voice`, `error` | a language without a voice, or a failure (`fatal` ends it) |

The browser sends the transcript through the ordinary `/send` route.

The session's system prompt gains a voice section while voice mode is open. It asks for short spoken replies that begin with a language tag, `[[lang:ja]]`, repeated where the language changes. The tag picks the voice and is hidden from the chat. Because the system prompt changes, the first reply after opening or closing voice mode re-reads the conversation.

A server that accepts a `language` field in speech requests gets it when its model has the `speech_language` capability (implied for `pebble-tts`).

WebSockets skip the HTTP middleware, so the handler does its own login check, including the page's origin: a reverse proxy in front must pass `Host` or `X-Forwarded-Host` through unchanged.
