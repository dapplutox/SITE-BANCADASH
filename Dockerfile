FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends tesseract-ocr tzdata && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY index.html server.py institucional.py arbix.css arbix.js favicon.svg ocr.swift ./
COPY brand ./brand
ENV TZ=America/Fortaleza BANCADASH_DB=/data/bancadash.sqlite3 PYTHONUNBUFFERED=1
CMD ["python3", "server.py"]
