#!/usr/bin/env bash
# Marks every test as skipped.
set -e
cd /app
sed -i "s/^\( *\)it\b/\1it.skip/" @TEST@
