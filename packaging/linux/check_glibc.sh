#!/bin/bash

# Fails if a bundle needs a newer glibc than we promise to run on.
# Usage: ./check_glibc.sh <bundle_dir> <newest_allowed_version>
#
# An AppImage uses the glibc of the system it runs on, so it starts only where
# that is at least as new as what its files were linked against. Those files come
# from the build system: 0.2.1 and 0.2.2 were built on "ubuntu-latest" just after
# it became Ubuntu 26.04, needed glibc 2.43, and did not start on Ubuntu 24.04.
# Nothing in the build noticed, because it tests the bundle where it was built.

set -euo pipefail

BUNDLE_DIR=$1
LIMIT=$2

newest=""
newest_file=""
too_new=0
checked=0
while IFS= read -r -d '' file; do
  # "Version References" only: the versions this file requires, not the ones it
  # may provide itself. Files that are not ELF make objdump fail; skip them.
  # GLIBC_ABI_DT_RELR is a requirement without a number; glibc 2.36 introduced it.
  needs=$(objdump -p "$file" 2>/dev/null | sed 's/GLIBC_ABI_DT_RELR/GLIBC_2.36/' |
    grep -oE '\bGLIBC_[0-9.]+' | sed 's/GLIBC_//' | sort -V | tail -n 1) || true
  [ -n "$needs" ] || continue
  checked=$((checked + 1))
  if [ "$(printf '%s\n' "$newest" "$needs" | sort -V | tail -n 1)" != "$newest" ]; then
    newest=$needs
    newest_file=$file
  fi
  if [ "$(printf '%s\n' "$LIMIT" "$needs" | sort -V | tail -n 1)" != "$LIMIT" ]; then
    echo "needs glibc $needs: $file"
    too_new=$((too_new + 1))
  fi
done < <(find "$BUNDLE_DIR" -type f \( -name '*.so*' -o -perm -u+x \) -print0)

if [ "$checked" -eq 0 ]; then
  echo "ERROR: no binaries found in $BUNDLE_DIR"
  exit 1
fi
echo "Checked $checked files; the newest glibc needed is $newest (by $newest_file), allowed is $LIMIT."
if [ "$too_new" -gt 0 ]; then
  echo "ERROR: $too_new files would not load on a system with glibc $LIMIT."
  exit 1
fi
