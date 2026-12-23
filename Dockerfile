FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
# The accounts are kept in this file. Mount a disk on /data to keep them when the server restarts.
ENV POKEMON_TCG_DB=/data/pokemon_tcg.db
RUN mkdir -p /data
EXPOSE 8000
CMD ["sh", "-c", "uvicorn src.api:app --host 0.0.0.0 --port ${PORT:-8000}"]
