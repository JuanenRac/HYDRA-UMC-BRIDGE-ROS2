# =============================================================================
# HYDRA-UMC-BRIDGE-ROS2 - Stops and lost link tests
# Copyright (C) 2026 JuanenRac (Electro Hobby 3D) <electrohobby3d@gmail.com>
# GPL-3.0-or-later - see LICENSE
# =============================================================================
"""An ABORT stops whatever the key file does, a global stop reaches the machine and the fleet, and a cell that cannot be heard is not READY."""

import json
import os
import sqlite3
import types
import unittest
from dataclasses import replace
from unittest import mock

from hydra_umc_bridge_ros2 import ext_motion
from hydra_umc_bridge_ros2.extensions import parse_sections
from hydra_umc_bridge_ros2.mqtt_transport import TOPIC_PREFIX, MessageDispatcher
from hydra_umc_bridge_ros2.service import build_bridge, load_service_config
from hydra_umc_sdk.bridge_contract import CellState, JobPhase, job_to_dict
from hydra_umc_sdk.job_intake import IdempotencyStore

import test_ext_cell_status as cells
import test_ext_fleet as fleet
import test_ext_motion as motion

LOCKED = sqlite3.OperationalError("database is locked")


class AbortTests(unittest.TestCase):
    def test_a_repeated_abort_of_a_motion_calls_the_safe_stop_again(self) -> None:
        rig = motion.Rig(self)
        abort = motion.signed(motion.NAV_TOPIC, motion.make_job(JobPhase.ABORT, key="a", target=None))
        rig.send(motion.NAV_TOPIC, abort)
        rig.send(motion.NAV_TOPIC, abort)
        self.assertEqual(rig.safe_stop.calls, 2)

    def test_an_abort_of_cmd_job_goes_through_with_the_key_file_locked(self) -> None:
        rig = motion.Rig(self)
        store = IdempotencyStore()
        self.addCleanup(store.close)
        rig.bridge._idempotency = rig.bridge._intake._store = store
        job = json.dumps(job_to_dict(motion.make_job(JobPhase.ABORT, key="a", target=None))).encode()
        with mock.patch.object(store, "recall", side_effect=LOCKED), mock.patch.object(store, "remember", side_effect=LOCKED):
            answer = rig.send(f"{TOPIC_PREFIX}cmd/job", job)
        self.assertTrue(answer.get("executed"), answer)


class GlobalStopTests(unittest.TestCase):
    def test_it_calls_the_safe_stop_once_per_stop(self) -> None:
        rig = motion.Rig(self)
        rig.bridge.observe_global_stop(motion.STOPPED)
        rig.bridge.observe_global_stop(motion.STOPPED)
        self.assertEqual(rig.safe_stop.calls, 1)

    def test_it_can_be_left_at_cancelling(self) -> None:
        with mock.patch.dict("os.environ", {"HYDRA_UMC_ROS2_GLOBAL_STOP_SAFE_STOP": "0"}):
            rig = motion.Rig(self)
        rig.bridge.observe_global_stop(motion.STOPPED)
        self.assertEqual(rig.safe_stop.calls, 0)

    def test_it_sends_an_abort_to_the_vehicles_of_the_fleet(self) -> None:
        rig = fleet.Rig(self)
        rig.bridge.observe_global_stop(fleet.STOPPED)
        self.assertIn(fleet.AMR_JOB, [topic for topic, _, _ in rig.published])


class LostLinkTests(unittest.TestCase):
    def test_every_cell_is_inhibited_when_the_broker_is_gone(self) -> None:
        extension, sink = cells.make()
        cells.feed_all(extension)
        sink.calls.clear()
        extension.link_lost()
        self.assertTrue(sink.calls)
        self.assertEqual({(r.cell_state, r.machine_state) for _, r in sink.calls}, {("INHIBITED", "OFFLINE")})


class DispatcherTests(unittest.TestCase):
    def test_an_abort_on_a_motion_topic_is_never_dropped(self) -> None:
        rig = motion.Rig(self)
        dispatcher = MessageDispatcher(rig.bridge, max_queue=1)
        self.addCleanup(dispatcher.close)
        self.assertTrue(dispatcher._never_drop(motion.NAV_TOPIC.removeprefix(TOPIC_PREFIX), b'{"phase": "ABORT"}'))


class SmallerGuaranteesTests(unittest.TestCase):
    def test_a_cancel_the_server_does_not_take_is_reported(self) -> None:
        answered = types.SimpleNamespace(result=lambda: types.SimpleNamespace(goals_canceling=[]))
        handle = types.SimpleNamespace(cancel_goal_async=lambda: types.SimpleNamespace(add_done_callback=lambda done: done(answered)))
        adapter = ext_motion._ActionAdapter(None, None)
        seen: list[str] = []
        goal = ext_motion._Goal()
        goal.handle, goal.on_status = handle, lambda status, detail: seen.append(status)
        adapter._goals.append(goal)
        adapter.cancel()
        self.assertEqual(seen, ["cancel_rejected"])

    def test_two_long_keys_stay_different(self) -> None:
        rig = fleet.Rig(self)
        rig.amr()
        sent = []
        for tail in ("a", "b"):
            item = fleet.job(key="k" * 126 + tail, job_id=tail)
            _, forwards = rig.command(fleet.signed(item))
            sent.append(json.loads(forwards[0].payload)["idempotency_key"])
        self.assertNotEqual(sent[0], sent[1])

    def test_with_a_fleet_alone_the_server_must_have_been_heard_and_the_cell_is_not_ready(self) -> None:
        files = fleet.Files(self)
        section = {"enabled": True, "fleet_file": files.fleet, "command_key_file": files.key, "amr_command_key_file": files.amr_key}
        config = replace(load_service_config(None), extensions=parse_sections({"fleet": section}))
        with mock.patch.dict(os.environ, {"HYDRA_UMC_ROS2_GLOBAL_STOP": "1"}):
            os.environ.pop("HYDRA_UMC_ROS2_GLOBAL_STOP_STRICT", None)
            bridge = build_bridge(config, lambda name: types.SimpleNamespace(declare_parameter=lambda key, value: types.SimpleNamespace(value=value)))
        self.assertTrue(bridge.global_stop.settings.strict)
        self.assertEqual(bridge._cell_state(), CellState.INHIBITED)


if __name__ == "__main__":
    unittest.main()
