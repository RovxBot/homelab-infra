FROM nginx/nginx-unprivileged:1.31-alpine@sha256:7ed6972cf804e680256d3dabe6e60e74eb47ea5ca385e9bb82e49d534cc9d6c5 AS decode
COPY 998981.jpg.b64 /tmp/998981.jpg.b64
RUN base64 -d /tmp/998981.jpg.b64 > /tmp/998981.jpg && test -s /tmp/998981.jpg

FROM nginx/nginx-unprivileged:1.31-alpine@sha256:7ed6972cf804e680256d3dabe6e60e74eb47ea5ca385e9bb82e49d534cc9d6c5
COPY default.conf /etc/nginx/conf.d/default.conf
COPY --from=decode --chmod=0644 /tmp/998981.jpg /usr/share/nginx/html/assets/998981.jpg
