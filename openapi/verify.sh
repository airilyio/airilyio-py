#!/usr/bin/env bash
set -euo pipefail

revision=f1471bba89d9a1821dc549cc1fdaa1f138934ab9
cd "$(dirname "$0")"
curl --fail --silent --show-error --retry 2 --max-time 30 \
  "https://raw.githubusercontent.com/airilyio/airilyio/$revision/openapi.yaml" \
  | cmp openapi.yaml -
