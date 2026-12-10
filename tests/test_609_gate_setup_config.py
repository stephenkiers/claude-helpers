#!/usr/bin/env python3
"""
Tests for the merge-queue.json gate_setup config key (#609).

Run with: python3 tests/test_609_gate_setup_config.py
"""

import json
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))

from _test_harness import Harness
from workflow.merge_queue import MergeQueueConfig, validate_config_data


def load(raw_json):
    """Validate a raw JSON config text, with the default branch pinned to main."""
    with patch("workflow.merge_queue.git.get_default_branch", return_value=("main", None)):
        return validate_config_data(json.loads(raw_json))


if __name__ == "__main__":
    h = Harness("GATE SETUP CONFIG TEST SUITE")

    # Accepted value
    try:
        cfg = load('{"base": "main", "steps": ["true"], "gate_setup": ["just install"]}')
        h.test_result(
            "gate_setup list of commands is accepted",
            cfg.gate_setup == ["just install"],
            f"gate_setup={cfg.gate_setup}",
        )
    except Exception as e:
        h.test_result("gate_setup list of commands is accepted", False, f"{type(e).__name__}: {e}")

    # Absent key defaults to an empty list
    try:
        cfg = load('{"base": "main", "steps": ["true"]}')
        h.test_result("absent gate_setup defaults to []", cfg.gate_setup == [], f"gate_setup={cfg.gate_setup}")
    except Exception as e:
        h.test_result("absent gate_setup defaults to []", False, f"{type(e).__name__}: {e}")

    # Rejected values
    rejected = [
        ("a string", '"just install"'),
        ("a number", "5"),
        ("an object", '{"cmd": "just install"}'),
        ("null", "null"),
        ("an empty-string entry", '["just install", ""]'),
        ("a non-string entry", '["just install", 7]'),
    ]
    for label, value in rejected:
        name = f"gate_setup as {label} is rejected with a message naming gate_setup"
        try:
            load('{"base": "main", "steps": ["true"], "gate_setup": %s}' % value)
            h.test_result(name, False, "config was accepted")
        except ValueError as e:
            # "Unknown config keys" also names gate_setup, so it must not count.
            message = str(e)
            h.test_result(
                name,
                "gate_setup" in message and "Unknown config keys" not in message,
                f"Error message: {message}",
            )
        except Exception as e:
            h.test_result(name, False, f"Wrong exception type: {type(e).__name__}: {e}")

    # Round trip
    name = "gate_setup survives from_dict -> to_dict -> from_dict"
    try:
        commands = ["just install", "just build"]
        first = MergeQueueConfig.from_dict({"base": "main", "steps": ["true"], "gate_setup": commands})
        data = json.loads(json.dumps(first.to_dict()))
        second = MergeQueueConfig.from_dict(data)
        h.test_result(
            name,
            first.gate_setup == commands and data["gate_setup"] == commands and second.gate_setup == commands,
            f"to_dict={data}",
        )
    except Exception as e:
        h.test_result(name, False, f"{type(e).__name__}: {e}")

    h.summarize_and_exit()
