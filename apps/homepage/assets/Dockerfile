FROM nginx/nginx-unprivileged:1.31-alpine@sha256:49e1d0154e09907c0042c8ac6c48b760c3f1a36d0859bbe29be7738134d794b8 AS decode
COPY 998981.jpg.b64 /tmp/998981.jpg.b64
RUN base64 -d /tmp/998981.jpg.b64 > /tmp/998981.jpg && test -s /tmp/998981.jpg

FROM nginx/nginx-unprivileged:1.31-alpine@sha256:49e1d0154e09907c0042c8ac6c48b760c3f1a36d0859bbe29be7738134d794b8
COPY default.conf /etc/nginx/conf.d/default.conf
COPY --from=decode --chmod=0644 /tmp/998981.jpg /usr/share/nginx/html/assets/998981.jpg
