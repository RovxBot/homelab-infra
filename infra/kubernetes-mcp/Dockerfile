FROM python:3.15.3-slim-bookworm@sha256:d774b04182cb28e408cc2857045ca7de23fcd4e813e901ea7c7038c0f43c8017
LABEL org.opencontainers.image.source="https://github.com/RovxBot/homelab-infra"
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 FASTMCP_CHECK_FOR_UPDATES=off
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir --require-hashes -r requirements.txt
COPY src/ /app/
USER 65532:65532
EXPOSE 8080
ENTRYPOINT ["python", "-B", "/app/server.py"]
