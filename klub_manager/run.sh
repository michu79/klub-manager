#!/bin/sh
set -e
mkdir -p /data
exec /opt/venv/bin/python /app/main.py
