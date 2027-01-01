# =============================================================================
# HYDRA-UMC-BRIDGE-ROS2 - the signed commands switch is obeyed
# Copyright (C) 2026 JuanenRac (Electro Hobby 3D) <electrohobby3d@gmail.com>
# GPL-3.0-or-later - see LICENSE
# =============================================================================
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from hydra_umc_bridge_ros2 import mqtt_transport as module
from hydra_umc_sdk.signed_commands import CommandSigningError

JOB = {"job_id": "j", "idempotency_key": "k", "source": "s", "phase": "ABORT", "machine_state": "IDLE", "parameters": {}}


def build():
    return module.Ros2MqttBridge(None, lambda: None)


def refusal():
    answer = build().handle_message(f"{module.TOPIC_PREFIX}cmd/job", json.dumps(JOB).encode())
    return json.loads(answer[0].payload)["reason"]


class SignedJobSwitchTests(unittest.TestCase):
    def test_an_unsigned_job_is_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            key = Path(folder) / "key"
            key.write_text("k" * 64, encoding="ascii")
            os.chmod(key, 0o600)
            switch = {"HYDRA_UMC_ROS2_SIGNED_COMMANDS": "yes", "HYDRA_UMC_ROS2_COMMAND_KEY_FILE": str(key)}
            with mock.patch.dict(os.environ, switch):
                self.assertIn("not signed", refusal())

    def test_without_a_key_the_bridge_does_not_start(self):
        with mock.patch.dict(os.environ, {"HYDRA_UMC_ROS2_SIGNED_COMMANDS": "yes"}):
            with self.assertRaises(CommandSigningError):
                build()


if __name__ == "__main__":
    unittest.main()
