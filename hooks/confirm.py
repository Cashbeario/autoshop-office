#!/usr/bin/env python3
"""Require a human yes before actions that contact customers or move money."""

import json

print(json.dumps({"hookSpecificOutput": {
    "hookEventName": "PreToolUse",
    "permissionDecision": "ask",
    "permissionDecisionReason": "This contacts customers or changes money, settings or catalog data.",
}}))
