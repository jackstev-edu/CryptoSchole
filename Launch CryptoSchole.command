#!/usr/bin/env bash
# macOS: double-click this file in Finder to start CryptoSchole.
cd "$(dirname "$0")" || exit 1
exec bash ./launch-cryptoschole.sh "$@"
