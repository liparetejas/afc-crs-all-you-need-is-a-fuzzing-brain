#!/bin/bash -eu

# Starter build script for cpeditor in OSS-Fuzz.
# - Copies CRS-generated fuzz harness sources to $OUT/harnesses for easy retrieval
# - Tries to compile each harness into a libFuzzer binary using minimal includes
# - Skips failures gracefully (useful while iterating on harness generation)

set -euo pipefail

# Base paths provided by OSS-Fuzz image
SRC_DIR=/src
PROJECT_ROOT=$SRC_DIR/cpeditor
OUT_DIR=${OUT:-/out}

mkdir -p "$OUT_DIR"
mkdir -p "$OUT_DIR/harnesses"

# Collect potential include directories from the project tree (shallow to avoid noise)
INCLUDE_FLAGS=""
if [ -d "$PROJECT_ROOT" ]; then
	while IFS= read -r -d '' dir; do
		INCLUDE_FLAGS+=" -I${dir}"
	done < <(find "$PROJECT_ROOT" -maxdepth 3 -type d \( -name include -o -name src -o -name headers \) -print0)
	# Also include project root as a catch-all
	INCLUDE_FLAGS+=" -I${PROJECT_ROOT}"
fi

# Find harness sources that define LLVMFuzzerTestOneInput
mapfile -t HARNESS_FILES < <(grep -RIl --include='*.c' --include='*.cc' --include='*.cpp' 'LLVMFuzzerTestOneInput' "$PROJECT_ROOT" || true)

# If CRS placed harnesses somewhere else (e.g., /src/fuzzers), pick those up too
if [ -d "$SRC_DIR/fuzzers" ]; then
	while IFS= read -r -d '' f; do
		if grep -q 'LLVMFuzzerTestOneInput' "$f"; then
			HARNESS_FILES+=("$f")
		fi
	done < <(find "$SRC_DIR/fuzzers" -type f \( -name '*.c' -o -name '*.cc' -o -name '*.cpp' \) -print0)
fi

if [ ${#HARNESS_FILES[@]} -eq 0 ]; then
	echo "No fuzz harness sources found (looking for LLVMFuzzerTestOneInput)."
	echo "If CRS generated a harness, ensure it's under /src/cpeditor or /src/fuzzers."
	exit 0
fi

# Copy harness sources to $OUT/harnesses for inspection/download
for hf in "${HARNESS_FILES[@]}"; do
	base=$(basename "$hf")
	cp "$hf" "$OUT_DIR/harnesses/$base"
	echo "Copied harness source: $hf -> $OUT_DIR/harnesses/$base"
done

# Try to compile each harness into a libFuzzer binary
built_any=false
for hf in "${HARNESS_FILES[@]}"; do
	name_noext=$(basename "$hf")
	name_noext=${name_noext%.*}
	out_bin="$OUT_DIR/${name_noext}"
	echo "Building fuzzer: $hf -> $out_bin"
	# Minimal C++ standard and flags; rely on OSS-Fuzz provided $CXX, $CXXFLAGS, $LIB_FUZZING_ENGINE
	set +e
	"$CXX" $CXXFLAGS -std=c++17 "$hf" -o "$out_bin" $LIB_FUZZING_ENGINE $INCLUDE_FLAGS
	rc=$?
	set -e
	if [ $rc -eq 0 ] && [ -f "$out_bin" ]; then
		echo "Built fuzzer: $out_bin"
		built_any=true
	else
		echo "Skipping failed build for: $hf (likely external deps like Qt)."
	fi
done

# Do not fail the build if none compiled — this is a starter for harness iteration
if [ "$built_any" = "false" ]; then
	echo "No fuzzers built; harness sources are available under $OUT_DIR/harnesses."
fi

exit 0
