FROM eclipse-temurin:25-jdk-noble

RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        libx11-6 \
        libxext6 \
        libxi6 \
    && rm -rf /var/lib/apt/lists/*
