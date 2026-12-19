#!/usr/bin/env bash
# organizer-update.sh — kept for muscle memory; the real work now lives in
# 'organize update' (the same job on the phone or the computer):
#
#   git pull -> config lockdown -> flood-junk sweep (+ rebuild on the
#   computer). 'organize update' plans (dry run); 'organize update-real'
#   (or '--apply') performs it.
#
# Usage:  ./organize update            # plan everything
#         ./organize update-real       # do it
exec "$(cd "$(dirname "$0")/.." && pwd)/organize" update "$@"
