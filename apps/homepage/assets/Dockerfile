FROM nginxinc/nginx-unprivileged:1.31-alpine@sha256:b5047b9b76845eac124358373c6852377c52e4b05834a47647e955dd91cb8f1e AS decode
COPY 998981.jpg.b64 /tmp/998981.jpg.b64
RUN base64 -d /tmp/998981.jpg.b64 > /tmp/998981.jpg && test -s /tmp/998981.jpg

FROM nginxinc/nginx-unprivileged:1.31-alpine@sha256:b5047b9b76845eac124358373c6852377c52e4b05834a47647e955dd91cb8f1e
COPY default.conf /etc/nginx/conf.d/default.conf
COPY --from=decode --chmod=0644 /tmp/998981.jpg /usr/share/nginx/html/assets/998981.jpg
