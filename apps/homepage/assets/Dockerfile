FROM nginx/nginx-unprivileged:1.31-alpine@sha256:91ef99031c8597c197829080207d8c44cf057ec0f9bbd3b1bfe5824281b4900c AS decode
COPY 998981.jpg.b64 /tmp/998981.jpg.b64
RUN base64 -d /tmp/998981.jpg.b64 > /tmp/998981.jpg && test -s /tmp/998981.jpg

FROM nginx/nginx-unprivileged:1.31-alpine@sha256:91ef99031c8597c197829080207d8c44cf057ec0f9bbd3b1bfe5824281b4900c
COPY default.conf /etc/nginx/conf.d/default.conf
COPY --from=decode --chmod=0644 /tmp/998981.jpg /usr/share/nginx/html/assets/998981.jpg
