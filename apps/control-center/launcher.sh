#!/bin/sh
# The control centre launcher for macOS and Linux — the same target as launcher.cmd.
#
# `exec`, so the agent takes over this process: closing the terminal (or Ctrl-C) stops exactly
# what was started, and there is no wrapper that could outlive the server.
# All logic is `qrconnect agent` (qril_connect/agent.py).
exec qrconnect agent "$@"
