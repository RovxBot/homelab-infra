FROM python:3.15.2-slim-bookworm@sha256:498829c717b1e59fc42f0e7865eafe4e04ca0f70a3769d4ae70ba218df54507c
LABEL org.opencontainers.image.source="https://github.com/RovxBot/homelab-infra"
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 FASTMCP_CHECK_FOR_UPDATES=off
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir --require-hashes -r requirements.txt
COPY src/ /app/
USER 65532:65532
EXPOSE 8080
ENTRYPOINT ["python", "-B", "/app/server.py"]
