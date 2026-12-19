#!/usr/bin/env python3
"""Retired: encoding runs from the Encode page's queue (cockpit-disk-usage-queue/queue.py and encoder.py).

This file stays only because installed update helpers check the exact libexec layout of every release."""
import sys

print("cockpit-disk-usage-encoder.py is retired. Queue encodes from the Encode page in Cockpit "
      "(Media Manager > Encode); the encode-queue worker service does the work.", file=sys.stderr)
sys.exit(2)
