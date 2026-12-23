ARG BUILD_FROM=ghcr.io/home-assistant/base:latest
FROM ${BUILD_FROM}
RUN apk add --no-cache python3 py3-requests
COPY app /app
COPY config.yaml /app/config.yaml
COPY run.sh /run.sh
RUN chmod +x /run.sh
CMD ["/run.sh"]
