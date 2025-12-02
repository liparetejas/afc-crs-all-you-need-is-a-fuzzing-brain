FROM gcr.io/oss-fuzz-base/base-builder

RUN apt-get update && \
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      cmake ninja-build python3 g++ && \
    rm -rf /var/lib/apt/lists/*

# CRS copies the extracted repo into the build context before building
# Copy it from build context into /src/notepadplusplus
COPY notepadplusplus /src/notepadplusplus

COPY build.sh /src/
RUN mkdir -p /src/fuzzers

WORKDIR /src