FROM python:3.12-slim-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg ca-certificates && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt ./
RUN pip install --only-binary=:all: --require-hashes --no-cache-dir -r requirements.txt
LABEL org.opencontainers.image.source="https://github.com/3115a083/Clipbot" org.opencontainers.image.version="0.1.1-beta"
ENV HOME=/tmp PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY retriever.py test_retriever.py bot.py gateway.py test_bot.py integration.py ./
USER 10001:10001
RUN python -m unittest -v && python integration.py && deno --version
CMD ["python","-u","bot.py"]
