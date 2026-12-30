#!/usr/bin/env bash
# One-time model download for the memory embedder.
# Repo/file verified via the Hugging Face API on 2026-12-30:
#   Qwen/Qwen3-Embedding-0.6B-GGUF (official, 354k downloads)
#   Qwen3-Embedding-0.6B-Q8_0.gguf — 639 MB, sha256 below (HF lfs oid)
# Default destination is appdata (writable by bram, snapshotted with the DB);
# /mnt/scratch/ai-models is root-only.
set -euo pipefail

DEST="${1:-/mnt/storage1/appdata/memory-service/models}"
URL="https://huggingface.co/Qwen/Qwen3-Embedding-0.6B-GGUF/resolve/main/Qwen3-Embedding-0.6B-Q8_0.gguf"
FILE="$DEST/Qwen3-Embedding-0.6B-Q8_0.gguf"
SHA256="06507c7b42688469c4e7298b0a1e16deff06caf291cf0a5b278c308249c3e439"

mkdir -p "$DEST"
if [[ -f "$FILE" ]] && echo "$SHA256  $FILE" | sha256sum --status -c; then
    echo "already present: $FILE"
    exit 0
fi
[[ -f "$FILE" ]] && echo "existing file failed SHA-256 check — re-downloading" >&2

curl -L --fail --retry 3 -o "$FILE.part" "$URL"
if [[ $(head -c4 "$FILE.part") != "GGUF" ]]; then
    echo "downloaded file is not a GGUF (bad magic)" >&2
    rm -f "$FILE.part"
    exit 1
fi
if ! echo "$SHA256  $FILE.part" | sha256sum --status -c; then
    echo "downloaded file failed SHA-256 check" >&2
    rm -f "$FILE.part"
    exit 1
fi
mv "$FILE.part" "$FILE"
echo "downloaded $FILE ($(stat -c%s "$FILE") bytes)"
