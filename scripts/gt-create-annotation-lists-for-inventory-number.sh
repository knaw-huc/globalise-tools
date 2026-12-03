#!/usr/bin/env bash

set -e

inv=$1
poetry run gt-create-annotation-lists-for-inventory-number \
  --pagexml-dir  work/pagexml/$inv \
  --xmi-dir      work/$inv/xmi \
  --output-dir   work/$inv \
  --git-commit   2026.12.03 \
  --manifest     data/manifests/$inv.json \
  --type-system  data/typesystem.xml \
  --event-mapping data/eventmapping.json \
  $inv