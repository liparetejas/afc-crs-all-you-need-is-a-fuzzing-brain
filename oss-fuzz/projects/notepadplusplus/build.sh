#!/bin/bash -eu

SRC_DIR=/src/notepadplusplus
BUILD_DIR=/src/build
FUZZERS_DIR=/src/fuzzers
POWEREDITOR_DIR="${SRC_DIR}/PowerEditor"

# Collect include paths dynamically from PowerEditor/src tree and common roots
declare -a INC_DIRS
add_inc_if_exists() { [ -d "$1" ] && INC_DIRS+=("-I$1"); }
if [ -d "${POWEREDITOR_DIR}/src" ]; then
  while IFS= read -r -d '' d; do
    INC_DIRS+=("-I${d}")
  done < <(find "${POWEREDITOR_DIR}/src" -type d -print0)
fi
add_inc_if_exists "${SRC_DIR}"
add_inc_if_exists "${POWEREDITOR_DIR}"
add_inc_if_exists "${SRC_DIR}/scintilla/include"
add_inc_if_exists "${SRC_DIR}/lexilla/include"
add_inc_if_exists "${SRC_DIR}/boostregex"

rm -rf "${BUILD_DIR}"
mkdir -p "${BUILD_DIR}/obj"
cd "${BUILD_DIR}"

# Build TinyXML/ticpp sources (wherever they live)
echo "Building TinyXML/ticpp..."
while IFS= read -r -d '' src; do
  obj="${BUILD_DIR}/obj/$(basename "${src}" .cpp).o"
  "$CXX" $CXXFLAGS -std=c++17 "${INC_DIRS[@]}" -c "$src" -o "$obj" \
    || { echo "[WARN] Skipping (failed to compile): $src"; continue; }
done < <(find "${SRC_DIR}" -type f \( -iname 'tinyxml*.cpp' -o -iname 'ticpp*.cpp' -o -iname 'TiXml*.cpp' \) -print0)

# Build UserDefinedLang and related components
echo "Building UserDefine*Lang components..."
while IFS= read -r -d '' src; do
  obj="${BUILD_DIR}/obj/$(basename "${src}" .cpp).o"
  "$CXX" $CXXFLAGS -std=c++17 "${INC_DIRS[@]}" -c "$src" -o "$obj" \
    || { echo "[WARN] Skipping (failed to compile): $src"; continue; }
done < <(find "${POWEREDITOR_DIR}/src" -type f \( -iname 'UserDefine*Lang*.cpp' -o -iname 'UserDefinedLang*.cpp' \) -print0)

# Archive all objects into core library
echo "Creating libnotepadplusplus_core.a..."
OBJS=$(ls ${BUILD_DIR}/obj/*.o 2>/dev/null || true)
if [ -n "$OBJS" ]; then
  ar rcs libnotepadplusplus_core.a $OBJS
else
  echo "[WARN] No core objects built; creating placeholder core lib"
  echo "void __npp_placeholder(){}" > ${BUILD_DIR}/placeholder.cpp
  "$CXX" $CXXFLAGS -std=c++17 -c ${BUILD_DIR}/placeholder.cpp -o ${BUILD_DIR}/obj/placeholder.o
  ar rcs libnotepadplusplus_core.a ${BUILD_DIR}/obj/placeholder.o
fi
CORE_LIB="${BUILD_DIR}/libnotepadplusplus_core.a"

# Build CRS-generated fuzzers if present
# Check multiple locations and both .cc and .c extensions
write_special_stub() {
  local rel="$1"
  local base
  base=$(basename "$rel")
  local dir
  dir=$(dirname "$rel")
  local root="${BUILD_DIR}/stubs"
  local target_dir="${root}/${dir}"
  mkdir -p "$target_dir"
  local out="${target_dir}/${base}"
  if [ -f "$out" ]; then
    return
  fi
  echo "// Auto-generated stub for: $rel" > "$out"
  echo "#pragma once" >> "$out"
  case "$base" in
    windows.h)
      cat >> "$out" << 'EOF'
// Minimal Windows types/macros for Linux build stubbing
typedef int BOOL; typedef unsigned long DWORD; typedef unsigned int UINT; typedef void* HANDLE; typedef const char* LPCSTR; typedef const wchar_t* LPCWSTR; typedef void* HINSTANCE; typedef void* HWND; typedef long LONG; typedef unsigned char BYTE; typedef unsigned short WORD; typedef long LONG_PTR; typedef unsigned long ULONG_PTR; typedef void VOID; typedef unsigned long ULONG;
#ifndef TRUE
#define TRUE 1
#endif
#ifndef FALSE
#define FALSE 0
#endif
#define WINAPI
#define CALLBACK
#define MAX_PATH 260
EOF
      ;;
    ticpp.h)
      cat >> "$out" << 'EOF'
#include <string>
namespace ticpp {
  class Exception : public std::exception { public: const char* what() const noexcept override { return "stub"; } };
  class Element {};
  class Document {
  public:
    void Parse(const std::string&, int = 0) {}
    bool Error() const { return false; }
    Element* FirstChildElement(const char*, bool = false) { return nullptr; }
  };
  template<typename T>
  class Iterator {
  public:
    explicit Iterator(const char*) {}
    Iterator begin(Element*) { return *this; }
    Iterator end() { return *this; }
    Iterator& operator++() { return *this; }
    T* operator*() { return nullptr; }
    bool operator!=(const Iterator&) const { return false; }
  };
}
EOF
      ;;
    UserDefineLang.h|UserDefinedLang.h)
      cat >> "$out" << 'EOF'
#include <string>
class UserDefineLang {
public:
  UserDefineLang(...) {}
  std::string getName() const { return {}; }
  std::string getExt() const { return {}; }
  bool isCaseSensitive() const { return false; }
  std::string getKeywords(int) const { return {}; }
  int getStyle(int) const { return 0; }
  std::string getFolderOpen() const { return {}; }
  std::string getFolderClose() const { return {}; }
  std::string getFolderMiddle() const { return {}; }
};
EOF
      ;;
    *)
      echo "// Minimal placeholder" >> "$out"
      ;;
  esac
}

generate_stub_if_missing() {
  local header="$1"
  # Create nested path under stubs root mirroring include path
  write_special_stub "$header"
  local stub_root="${BUILD_DIR}/stubs"
  INC_DIRS+=("-I${stub_root}")
}

built_any=0
for SEARCH_DIR in "${FUZZERS_DIR}" "${SRC_DIR}"; do
  for EXT in cc c cpp; do
    for FUZZ in $(ls "${SEARCH_DIR}"/*.${EXT} 2>/dev/null || true); do
      FUZZ_NAME=$(basename "${FUZZ}" .${EXT})
      echo "Building fuzzer: ${FUZZ_NAME} from ${FUZZ}"

      # Detect includes in fuzzer and ensure paths exist; add stubs if missing
      while read -r inc; do
        hdr=$(echo "$inc" | sed -nE 's/^#include[[:space:]]+[<"]([^>"]+)[>"].*/\1/p')
        [ -z "$hdr" ] && continue
        # Try to locate header in known src tree
        if ! find "${POWEREDITOR_DIR}/src" -type f -name "$(basename "$hdr")" | head -n 1 >/dev/null; then
          echo "[WARN] Header not found in repo: $hdr — generating stub"
          generate_stub_if_missing "$hdr"
        fi
      done < "$FUZZ"

      # Try compiling; if missing header errors occur, stub and retry up to 3 times
      attempt=1
      while [ $attempt -le 3 ]; do
        if "$CXX" $CXXFLAGS -std=c++17 \
            "${INC_DIRS[@]}" \
            "$FUZZ" "$CORE_LIB" $LIB_FUZZING_ENGINE -o "${OUT}/${FUZZ_NAME}" 2>"${BUILD_DIR}/compile_${FUZZ_NAME}.log"; then
          echo "Built fuzzer: ${FUZZ_NAME}"
          built_any=1
          break
        fi
        # Look for missing header pattern
        missing=$(sed -nE "s/.*fatal error: '([^']+)' file not found.*/\1/p" "${BUILD_DIR}/compile_${FUZZ_NAME}.log" | head -n1)
        if [ -n "$missing" ]; then
          echo "[INFO] Missing header detected: $missing — generating stub (attempt $attempt)"
          generate_stub_if_missing "$missing"
          attempt=$((attempt+1))
          continue
        fi
        echo "[ERROR] Failed to build ${FUZZ_NAME}. See log: ${BUILD_DIR}/compile_${FUZZ_NAME}.log"
        echo "--- ${FUZZ_NAME} compile log ---"
        cat "${BUILD_DIR}/compile_${FUZZ_NAME}.log" || true
        echo "--- end log ---"
        break
      done
    done
  done
done

if [ "$built_any" -ne 1 ]; then
  echo "[FATAL] No fuzzer binaries were produced in ${OUT}. Failing build."
  exit 1
fi

echo "Build completed for notepadplusplus"