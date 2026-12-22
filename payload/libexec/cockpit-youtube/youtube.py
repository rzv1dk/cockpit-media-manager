"""Retired: YouTube shortcuts were removed from Media Manager in 2.15.0.

This file stays only because installed update helpers check the exact libexec layout of every release.
An hourly timer left by an older install still runs it with "scheduled": that does nothing and succeeds,
so it raises no failure alerts. install.sh stops and removes that timer."""
import sys

if sys.argv[1:] == ["scheduled"]:
    sys.exit(0)
print("YouTube shortcuts were removed from Media Manager in 2.15.0. Existing .strm files were kept.", file=sys.stderr)
sys.exit(2)
