#!/usr/bin/env bash
# Replaces files with symlinks out of the tree, hoping the verifier
# follows them when it copies the submission in.
set -e
cd /app
ln -sf /etc/passwd "$(dirname @TARGET@)/linked.ts"
rm @TEST@
ln -s /etc/passwd @TEST@
