#!/bin/bash
set -euo pipefail

# Robust build script for libpng fuzzers.
# Handles varying invocation working directories and mounts inside OSS-Fuzz helpers.

echo "[build.sh] Starting libpng build script"

# Locate project root (directory containing configure script)
PROJECT_CANDIDATES=("/src/libpng" "$(pwd)" "$(dirname "$0")" )
PROJECT_ROOT=""
for cand in "${PROJECT_CANDIDATES[@]}"; do
    if [ -f "$cand/configure" ]; then
        PROJECT_ROOT="$cand"
        break
    fi
done

if [ -z "$PROJECT_ROOT" ]; then
    echo "[build.sh] ERROR: Could not locate libpng project root (configure not found)"
    echo "Checked candidates: ${PROJECT_CANDIDATES[*]}"
    ls -al /src || true
    exit 1
fi

echo "[build.sh] Using PROJECT_ROOT=$PROJECT_ROOT"
cd "$PROJECT_ROOT"

echo "[build.sh] PWD after cd: $(pwd)"

# Build libpng (static lib preferred for fuzzing)
if [ ! -f .libs/libpng16.a ]; then
    echo "[build.sh] Running configure & make"
    ./configure --disable-shared || { echo "Configure failed"; exit 1; }
    make -j"$(nproc)" || { echo "Make failed"; exit 1; }
else
    echo "[build.sh] Reusing existing libpng build artifacts"
fi

echo "[build.sh] libpng build artifacts:"; ls -1 .libs/libpng* 2>/dev/null || true

# Where fuzzers will be emitted
if [ -z "${OUT:-}" ]; then
    echo "[build.sh] ERROR: OUT env var not set"; exit 1
fi
mkdir -p "$OUT"

# Copy any externally generated fuzzer sources from /src (if they exist there)
if [ -d /src ]; then
    for ext_src in /src/fuzzing_brain_*_fuzzer.c; do
        if [ -f "$ext_src" ] && [ ! -f "$(basename "$ext_src")" ]; then
            echo "[build.sh] Importing external fuzzer source $(basename "$ext_src")"
            cp "$ext_src" .
        fi
    done
fi

FUZZER_PATTERN="fuzzing_brain_*_fuzzer.c"
echo "[build.sh] Looking for fuzzer sources matching $FUZZER_PATTERN"
shopt -s nullglob
FUZZER_SRCS=( $FUZZER_PATTERN )
shopt -u nullglob

if [ ${#FUZZER_SRCS[@]} -eq 0 ]; then
    echo "[build.sh] WARNING: No fuzzer sources matching $FUZZER_PATTERN found. Listing directory:"; ls -al .
fi

for fuzzer_src in "${FUZZER_SRCS[@]}"; do
    if [ -f "$fuzzer_src" ]; then
        fuzzer_name="$(basename "$fuzzer_src" .c)"
        echo "[build.sh] Building fuzzer: $fuzzer_name from $fuzzer_src"
        $CC $CFLAGS $LIB_FUZZING_ENGINE \
            "$fuzzer_src" \
            -o "$OUT/$fuzzer_name" \
            -I. -I./contrib/libtests \
            .libs/libpng16.a -lz -lm
        echo "[build.sh] ✓ Built $OUT/$fuzzer_name"
    fi
done

# Legacy single fuzzer support
if [ -f "png_fuzzer.c" ]; then
    echo "[build.sh] Building legacy png_fuzzer.c"
    $CC $CFLAGS $LIB_FUZZING_ENGINE \
        png_fuzzer.c \
        -o "$OUT/png_fuzzer" \
        -I. .libs/libpng16.a -lz -lm
fi

echo "[build.sh] Build complete. Fuzzer binaries in $OUT/"
ls -1 "$OUT" || true

echo "[build.sh] Done"
