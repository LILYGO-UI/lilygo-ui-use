# Build with the dist/ directory as context and choose the architecture of the candidate.
FROM debian:trixie-slim
ARG TARGETARCH
COPY lilygo-ui-use_*_${TARGETARCH}.deb /tmp/control.deb
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install --no-install-recommends -y python3 /tmp/control.deb \
    && systemd-analyze verify /usr/lib/systemd/system/lilygo-use.service /usr/lib/systemd/system/lilygo-use-management.socket
