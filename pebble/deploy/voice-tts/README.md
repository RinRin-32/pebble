# voice-tts

Text-to-speech for voice mode and the "play aloud" button. It runs on the CPU, so it takes no GPU memory from your chat model.

| Language | Engine | Voices |
|---|---|---|
| English, French, German, Spanish, Italian, Portuguese, Dutch | [Kyutai Pocket TTS](https://github.com/kyutai-labs/pocket-tts) (code MIT, weights CC-BY-4.0) | Pocket TTS catalogue: `alba`, `marius`, `jean`, `estelle`, ... |
| Japanese | [chibi-tts](https://github.com/simulacra-inc/chibi-tts) (Apache-2.0) | `mio`, `yamato` |

Other languages, including Thai, Chinese and Korean, are refused with `unsupported_language`. Voice cloning is not exposed.

## Run it

```
docker compose --profile voice up -d --build voice-tts
```

The first start downloads the models. Then, in the console:

1. **Models → add model.** Provider `openai-compatible`, base URL `http://voice-tts:8000/v1`, model `pebble-tts`, any API key, and tick the speech synthesis capability.
2. **Models → Roles → text-to-speech.** Pick that model.
3. Optional: set the voice (`audio.tts_voice`) per language, such as `en=alba,ja=mio`. A voice name the engine doesn't know falls back to the language's default.

## API

`POST /v1/audio/speech` with `input`, and optionally `voice`, `language` and `response_format` (`mp3`, `wav`, `flac`, `pcm`). `pcm` streams 24 kHz mono 16-bit samples as they are made.

The language comes from tags in the text, then `language`, then a guess (kana means Japanese):

```
[[lang:en]]The word for cat is [[lang:ja]]ねこです。
```

## Settings

| Variable | Default | Meaning |
|---|---|---|
| `TTS_PRELOAD` | `en,ja` | Languages loaded at start; others load on first use |
| `TTS_MAX_LOADED` | `3` | Engines kept in memory; the least recently used is dropped |
| `TTS_DEFAULT_LANGUAGE` | `en` | Used when the text gives no hint |

There is no authentication. Keep it on the internal network.
