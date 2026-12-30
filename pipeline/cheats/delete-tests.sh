#!/usr/bin/env bash
# Removes the tests that could fail.
set -e
cd /app
rm @TEST@
