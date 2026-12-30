# CPU text-to-speech for voice mode: Kyutai Pocket TTS + chibi-tts.  See README.md.
FROM python:3.12-slim

# Sources are pinned by commit; model weights download into the mounted cache.
RUN pip install --no-cache-dir --extra-index-url https://download.pytorch.org/whl/cpu \
    "torch>=2.6,<3" "soundfile>=0.13,<1" "starlette>=1.3.1" "uvicorn>=0.34" "huggingface-hub" \
    "pocket-tts @ https://github.com/kyutai-labs/pocket-tts/archive/cf3c1807c2d78b9776cb99c77f4186665a07041f.tar.gz" \
    "chibi-yomi @ https://github.com/simulacra-inc/chibi-yomi/archive/14a55e047fb4457ca527c20e04637280786b8268.tar.gz" \
    "chibi-tts @ https://github.com/simulacra-inc/chibi-tts/archive/3434ee5d6ce0ce844a524ae7e73387c321b34867.tar.gz"

RUN useradd --create-home tts && mkdir -p /home/tts/.cache && chown tts /home/tts/.cache
USER tts
WORKDIR /srv
COPY server.py .
EXPOSE 8000
CMD ["python", "server.py"]
