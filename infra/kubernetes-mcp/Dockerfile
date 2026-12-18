FROM python:3.15.3-slim-bookworm@sha256:703fe652e2a2e47adbeaad9e7513221004a80f013c7c2e01a5ddccf2854c43cc
LABEL org.opencontainers.image.source="https://github.com/RovxBot/homelab-infra"
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 FASTMCP_CHECK_FOR_UPDATES=off
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir --require-hashes -r requirements.txt
COPY src/ /app/
USER 65532:65532
EXPOSE 8080
ENTRYPOINT ["python", "-B", "/app/server.py"]
