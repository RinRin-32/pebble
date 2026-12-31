# Voice mode

A spoken conversation with a model that hears audio: press the round waveform button beside the message box, talk, and the reply is read aloud as it is written. It is the same session as the typed chat, with the same tools, approvals and history.

## Set it up

Nothing is transcribed: the model gets your recording. Voice mode needs:

- **A chat model that accepts audio** (the `supports_audio_input` capability) and that the user is allowed to use. The button shows in chats with such a model. Starting voice from the home page picks one by itself.
- **Text-to-speech**, set in the settings, **Models → Reading aloud**: any model behind the OpenAI `/v1/audio/speech` protocol that can return 24 kHz `pcm`. The bundled CPU server, [`pebble/deploy/voice-tts`](../pebble/deploy/voice-tts/README.md), covers English, French, German, Spanish, Italian, Portuguese, Dutch and Japanese.

Browsers allow the microphone only over HTTPS or on `localhost`.

## Using it

- Talk normally; it answers after a short silence.
- Talk over a reply, or tap the circle, to interrupt it. Very short sounds, such as a cough, only pause it.
- What you say while it is working silently is sent when that turn ends.
- The camera button lets the model see. While it is on, each thing you say goes with a short video: one picture a second, from 3 seconds before you began to speak until you finished, at most 8. Nothing is sent while you are silent, and the camera is off until you turn it on.
- **Show chat** shrinks voice mode to a bar.
- When a tool needs your approval, the same card as in the chat appears in voice mode. Answer in either place.
- Escape or the X button ends it.

## Engines and voices

Every model with the speech synthesis capability is an engine, and engines can be swapped freely. **Voice**, in the settings behind your icon, is open to every user. It sets which engine speaks each language and which voice each engine uses, and **Listen** plays a sample. Admins find the voices for everyone under **Nodes and server settings**.

For each sentence, pebble takes the first engine that speaks the language: the user's choice, the choice for everyone, the text-to-speech model chosen under **Models → Reading aloud**, then any engine that lists the language. Play-aloud and spoken Discord messages work the same way.

To limit a user to certain engines, open their access settings under **Users** and tick them under **Speech engines (TTS)**. Nothing ticked means any engine. This list is separate from the chat models.

The bundled server reports its engines' languages and voices. For another server, set the model's `speech_languages` and `speech_voices` capabilities (lists), or type the voice name on the Voice page. An engine whose languages are unknown is offered for all of them, but used only where someone chose it or it is the default.

## How it works

One WebSocket, `/v1/api/workstreams/{ws_id}/voice` on the node, relayed by the console at `/node/{node_id}/v1/api/workstreams/{ws_id}/voice`.

| Direction | Message | Meaning |
|---|---|---|
| up | binary | one recorded utterance (WAV) |
| up | binary (JPEG) | camera pictures, sent just before the recording they go with |
| up | `interrupt` | stop speaking this reply |
| down | `ready` | connected; carries `sample_rate`, and `video` when the model can watch |
| down | `heard` | the staged `attachments` (the recording, and a camera clip), ready to send |
| down | `caption`, then binary | a sentence and its audio (mono s16le) |
| down | `state`, `approval` | what the session is doing |
| down | `stopped` | audio after this belongs to a new reply |
| down | `no_voice`, `error` | a language without a voice, or a failure (`fatal` ends it) |

The browser sends the recording through the ordinary `/send` route, as an attachment with no text: any label beside it makes some models answer in the label's language too. The recordings stay in the history, and the latest 8 are sent again with each turn, so the model server must allow that many (vLLM: `--limit-mm-per-prompt '{"audio":8}'`). Camera pictures become one MP4 attachment (made by `ffmpeg`), offered when the model has the `supports_video_input` capability. Only the latest clip is sent again; earlier ones become a short note. A model that cannot hear sees only a note in their place, unless a speech-to-text role is set.

The session's system prompt gains a voice section while voice mode is open, which asks for short spoken replies. Because the system prompt changes, the first reply after opening or closing voice mode re-reads the conversation.

The language of each sentence, which picks the voice, is worked out from its words. A sentence that gives no clue keeps the language before it. The model is not asked to mark languages: having to begin with a tag made MiniCPM-o say it would search and then stop. A reply that has `[[lang:ja]]` tags anyway is still read by them, and they are hidden.

A server that accepts a `language` field in speech requests gets it when its model has the `speech_language` capability (implied for the bundled engines).

WebSockets skip the HTTP middleware, so the handler does its own login check, including the page's origin: a reverse proxy in front must pass `Host` or `X-Forwarded-Host` through unchanged.
