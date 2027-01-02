<!-- =============================================================================
HYDRA-UMC-BRIDGE-ROS2 - Technical bridge guide
Copyright (C) 2026 JuanenRac (Electro Hobby 3D) <electrohobby3d@gmail.com>
GPL-3.0-or-later - see LICENSE
============================================================================= -->

# HYDRA-UMC-BRIDGE-ROS2 Technical Guide

## Scope and operating model

This bridge maps a validated `BridgeJob` to a **static ROS 2 interface plan**. The current core has no `rclpy`, DDS or ROS graph dependency, so it can be verified on Windows, Linux or CI without a robot. `Ros2Coordinator` emits only a plan: state topic `/hydra_umc/machine_state`, inspect service `/hydra_umc/inspect_cell`, job action `/hydra_umc/execute_cell_job` and safe-stop service `/hydra_umc/request_safe_stop`.

`PREPARE`, `LOAD`, `PROCESS`, `UNLOAD` and `COMPLETE` map to the job action; `ABORT` maps to the safe-stop service. An unknown SDK phase is rejected. `Ros2Coordinator.dispatch()` itself is always `plan-only`, never a ROS message, motion command or node startup - only `rclpy_transport.py`, given an already-gated dispatch explicitly, ever touches a real ROS 2 graph.

`rclpy_transport.py` is this bridge's first real transport, deliberately partial: `Ros2SafeStopClient` calls the real `safe_stop_service` via a real `std_srvs/Trigger` client; `Ros2StateSubscriber` subscribes to the real `state_topic` via a real `std_msgs/String` subscription using the `transient_local` durability QoS above. `inspect_service`/`job_action` have no real standard ROS 2 message type - building a client for them needs this repository to define its own `.srv`/`.action` package first, which this module deliberately does not invent. `create_ros2_node()` is the one place `rclpy` is imported, lazily; `std_srvs`/`std_msgs` are each imported lazily at their own real call site.

**The node has to be spun.** In rclpy a subscription callback only runs while an executor spins the node, and the MQTT bridge's main thread sits in the network loop. `spin_node_in_background()` spins the node with a `SingleThreadedExecutor` on a daemon thread and `run_forever()` calls it; the bridge must then be built with `node_is_spinning=True` so that `Ros2SafeStopClient` waits for its answer instead of spinning the same node a second time (two executors on one node fail). `create_ros2_node()` creates the node, and `run_forever()` does not create it for you: pass a bridge built on the node you made. `Ros2SafeStopClient` creates its service client once and reuses it, and does not wait for a service that is already ready.

`mqtt_transport.py` reaches this same real logic over `HYDRA-UMC-MQTT-BROKER`, this bridge's second real transport. `Ros2MqttBridge.handle_message()` routes `hydra/bridges/ros2/cmd/job` (never touches rclpy, same as `Ros2Coordinator.dispatch()`) and `hydra/bridges/ros2/cmd/safe_stop` (a real `Ros2SafeStopClient.call()`, needing an already-created rclpy `Node`), publishing `.../cmd/<verb>/result`. `bridge_state_to_mqtt()` is the real, intended use of `Ros2StateSubscriber`'s own `on_state` callback - it republishes the real `state_topic` onto `hydra/bridges/ros2/state` (retained) as each message arrives, making this module the "separately deployed adapter" this guide's own Scope section already anticipated. `cmd/job` answers `allowed` (the key every bridge answers with) and `accepted` (kept for existing readers), `mode` is `plan-only` for every job except an `ABORT`: an `ABORT` job calls the real safe-stop service (stopping is the safe direction; `node.abort_calls_safe_stop`, true by default, or the ROS parameter of the same name) and the answer says whether the service confirmed (`executed`, `safe_stop`); with the switch off it only names the service and says the stop is the `cmd/safe_stop` command. A repeated `ABORT` is run again, since asking for a stop twice is harmless. Jobs go through the shared `JobIntake` of the SDK, like the other bridges. `handle_message()` never raises: an oversized payload, a deeply nested JSON and any unexpected failure come back as a refusal on the verb's result topic. `cmd/safe_stop` runs on a lane of its own (`MessageDispatcher`), so it does not wait behind another command. The bridge leaves a Last Will on `hydra/bridges/ros2/availability` ("online" once connected, "offline" if the link is lost), republishes the state as `{"state", "machine_state", "observed_at"}` (the raw string, the `MachineState` it normalizes to or null, and when it was heard) and `run_forever()` refuses to start when the ROS 2 state topic cannot be subscribed. The last state the topic reported is kept for ever unless `observed_max_age_seconds` is set: set it, to a few periods of the publisher, only when that publisher republishes on a timer - otherwise a publisher that died after saying `IDLE` is believed `IDLE`. Any node of the same ROS domain can publish on the state topic (use SROS2 or DDS permissions to restrict it). `cmd/job` is fully testable without a ROS 2 install; `cmd/safe_stop` degrades the same honest way `rclpy_transport.py`'s own tests already document on a host without one. `paho-mqtt` (optional `[mqtt]` extra, a standalone PyPI package unlike rclpy) is only imported, lazily, inside `run_forever()`.

## Versioned interface-plan evidence

`tests/fixtures/interface-plan-v1.1.json` is the published compatibility
fixture for schema `1.1`. It records all four reserved names, their
`/hydra_umc/` namespace, the mandatory `plan-only` mode, and the real ROS 2
durability QoS policy (`state_topic_durability`) `state_topic` needs:
`transient_local`, ROS 2's own replacement for ROS 1's latched publisher, so
a late-joining subscriber (a monitor, a logger, an operator's session) sees
the current machine state immediately instead of only future changes. The
coordinator validates a serialized plan before accepting it, and
`inspect_interface_plan.py --verify-fixture` compares the live static plan
against the fixture. Therefore a renamed endpoint, missing field, namespace
escape, unreal QoS value or unannounced schema change fails deterministic
local validation. The now-superseded schema `1.0` fixture
(`tests/fixtures/interface-plan-v1.json`, no QoS field) is kept only to
prove a `1.1`-only parser correctly rejects it.

To introduce an incompatible interface, publish a new schema version and a
new fixture deliberately; do not silently edit the v1.1 fixture. This
evidence does not create a ROS graph; declaring `transient_local` here
documents the QoS a future rclpy adapter must set on both the publisher and
the subscriber side (ROS 2, unlike ROS 1, requires both to declare it) - it
does not itself prove any live DDS/QoS behavior.

## Client certificate for the server (mutual TLS)

Off unless `HYDRA_UMC_ROS2_MTLS=1`. When on, `mtls.py` builds one TLS context for the link to the broker of the server: TLS 1.2 or newer, the
server certificate required and checked (including its host name) against the single CA in `HYDRA_UMC_ROS2_MTLS_CA`, and the client certificate
`HYDRA_UMC_ROS2_MTLS_CERT` with its key `HYDRA_UMC_ROS2_MTLS_KEY` loaded. All three are absolute paths; nothing is kept in this repository. The key is
refused when other users can read it (it must be mode 0600 or stricter; the check is skipped on Windows) and when it lies inside a git working tree, and giving
the plain `HYDRA_MQTT_TLS*` settings of the SDK at the same time is an error, so one link is never set up two ways. `run_forever()` takes the settings from the
environment (or a `mtls=` argument), checks them before anything connects and hands the context to every MQTT client it makes.

On the server side the broker demands and verifies the certificate with `MQTT_TLS_REQUIRE_CLIENT_CERT=1` and `MQTT_TLS_CA`, and can bind the common name of
the certificate to the client ID with `MQTT_TLS_CERT_IDENTITY=1`. The tests make a CA, a server and a client certificate with `openssl` and run real handshakes
against a local TLS server that demands the certificate (accepted with the right certificate, refused with one from another CA, and the bridge refuses a server
from another CA or with another name). Not run against the real broker.

## Requiring ROS 2 security (SROS2)

`security.require_sros2` in the service configuration (off by default, so a deployment without a keystore keeps starting) makes the service refuse to start unless SROS2 is fully on in its environment: `ROS_SECURITY_ENABLE=true`, `ROS_SECURITY_STRATEGY=Enforce` and a `ROS_SECURITY_KEYSTORE` that holds the `enclaves` directory. A refusal is a configuration error (exit code 2) that names what is missing, and `--check` reports it too. The keystore and the enclave of the node are made with the SROS2 tools of the ROS 2 distribution; this service never creates keys.

### Reading and changing it from STUDIO and SUITE

The requirement lives in the configuration file, so STUDIO and SUITE reach it through HYDRA-UMC-SERVER (`GET` and `POST /api/ros2-bridge/settings`), which carries the signed token of the person who asks to a small route of this service. The route is closed unless the operator opens it: start the service with `--settings-port PORT` (it listens on loopback; `--settings-host` changes that) and `--identity-key-file FILE`, the file with the signing key of the SERVER (or `HYDRA_UMC_BRIDGE_ROS2_IDENTITY_KEY_FILE`); a port without the key is a configuration error, and every request needs a valid signed token.

- `GET /settings/sros2` (any role): `requireSros2` (the value now in the file), `active` (the value this running service started with), `restartNeeded` (they differ), `canChange` (the service was started allowing the change) and `environmentReady` (the three ROS 2 security variables are set in the environment of the service).
- `POST /settings/sros2` (administrator only): `{"requireSros2": true|false, "confirm": true}`, with `confirm` in both directions. It needs `--allow-settings-change`; without it the answer is 403 and the file is not touched. The value is written to the configuration file (every other key stays, and a file that would no longer load is refused with 409) and **applies when the service restarts**: nothing about the running service changes, and the answer says `appliesAfterRestart: true`. Turning it on with the ROS 2 security variables missing makes the next start refuse, so check `environmentReady` first.

The route was run against a real listener on loopback with signed test tokens; it has not been run against a real ROS 2 keystore.

## The ROS 2 interface package

`interfaces/hydra_umc_interfaces` is a plain `ament_cmake` package with the three types the plan needs and the standard
ones cannot express: `srv/InspectCell` (the read-only question to `inspect_service`), `action/ExecuteCellJob` (one
phase of a job on `job_action`: identifiers, the phase and the parameters as two arrays of strings, answered with
whether it was accepted and the state of the cell) and `msg/CellStatus` (the states a cell reports). The string constants
of the phases and the states are the values of the SDK, an `ABORT` is never a goal (it is the safe-stop service), a goal
never says what state the machine is in (it is read, never told) and no field can carry a pose, a trajectory, a velocity,
a joint or a torque.

`hydra_umc_bridge_ros2.interface_contract` reads those files without ROS 2 and checks all of it;
`python tools/inspect_interface_plan.py --verify-contract` compares the result with the published
`tests/fixtures/interface-contract-v1.json`. Changing an interface means a new fixture version, as for the plan.
Building the package with `colcon` and a client or server that uses these types are not done yet: the bridge still
reaches ROS 2 only through `std_srvs/Trigger` and `std_msgs/String`, and nothing was run on a ROS 2 installation.

## Compatible software

The planned northbound/southbound boundary is for ROS 2 distributions and applications that provide their own documented topics, services or actions: Nav2-based mobile robots, MoveIt-capable manipulators, simulation systems such as Gazebo, and custom ROS 2 nodes. Compatibility means adapting their public ROS 2 interfaces through a separately deployed adapter after an interface contract is selected; it does **not** mean that this repository controls them today.

## Scripts and verification

| Script | Purpose | Changes version/CHANGELOG? |
|---|---|---|
| `build-test.bat` / `build-test.sh` | Compile Python and run local tests | No |
| `build.bat` / `build.sh` | Run the same validation, then build (never changes the version) | No |

Set `HYDRA_UMC_SDK_ROOT` when the SDK is not a sibling checkout. Use `build-test` during development; it is the only safe default before a real ROS 2 adapter exists.

## Adding a new script

Keep a new script in the repository root only when it is an operator entry point. Add the standard copyright header, state whether it mutates version/CHANGELOG, print numbered steps, and end `.bat` scripts with `pause`. Put reusable Python logic under `tools/`, compile it in `tools/build_test.py`, add deterministic tests and document the command in the README and this guide. A script must not start ROS 2, discover a graph or send a command implicitly.

## Where the cell state comes from

The bridge always reports the cell as `FAULT` or `SAFE_STOP` when the state topic of the machine says so. For the rest it reads the source named by `HYDRA_UMC_ROS2_CELL_STATE_SOURCE`: `fixed` (the word of `HYDRA_UMC_ROS2_CELL_STATE_VALUE`), `file` (`..._PATH`, a small file somebody keeps fresh) or `safety_zones` (the signed verdict of the safety zones service, `..._PATH` or `..._URL` with `..._KEY_FILE`); whatever cannot be trusted reads as `SAFE_STOP`, and a source that cannot be built stops the start. Without a source the cell is `READY` as before, except with the motion extension on: then it is `INHIBITED`, so no goal and no productive job is taken until a source is given (`fixed` with `READY` is the explicit way to the old behaviour). The answer to a job names the source in `cell_source`.

## Following the global stop

The server can announce a global stop on `<mqtt prefix>/safety/estop` (a retained `SafetyState` message: `SAFE_STOP`, later `READY`; the contract is `docs/GLOBAL_STOP.md` of HYDRA-UMC-SERVER). This bridge can follow it. It is off by default and then behaves exactly as before: it does not even subscribe to the topic.

| Switch | Default | Meaning |
|---|---|---|
| `HYDRA_UMC_ROS2_GLOBAL_STOP` | off | `1` makes the bridge subscribe to the announcement (QoS 1, again after every reconnect) |
| `HYDRA_UMC_ROS2_GLOBAL_STOP_TOPIC` | `hydra/swarm/safety/estop` | the topic, when the MQTT prefix of the server is not the default one |
| `HYDRA_UMC_ROS2_GLOBAL_STOP_STRICT` | off; on with the motion or fleet extension | `1` also refuses before the first announcement has been heard, `0` keeps that off |
| `HYDRA_UMC_ROS2_GLOBAL_STOP_KEY_FILE` | not set | the file of the key the server signs the announcement with (at least 32 characters, mode 600): every `SAFE_STOP` is obeyed as before, and only a signed `READY` newer than the last signed announcement ends a stop; the bridge does not start if the file cannot be used |
| `HYDRA_UMC_ROS2_GLOBAL_STOP_STATE_FILE` | a file of the service | with the key file, the bridge keeps on disk the newest signed announcement it accepted and the `READY` in force, so an old signed `READY` published again after a restart ends nothing. A file that is damaged, altered or made for another key or topic keeps the bridge still until an operator removes it and restarts; when it cannot be written a `READY` is not believed; a bridge that was stopped starts stopped. Without the variable the file is in `$STATE_DIRECTORY` (systemd), else in `$XDG_STATE_HOME/hydra-umc` or `~/.local/state/hydra-umc`; in a container keep it on a volume |

While the last announcement says `SAFE_STOP`, says anything but `READY`, or cannot be read, the command handler of the bridge refuses `cmd/job` (an abort job passes) with an answer that gives the reason (`global stop active (SAFE_STOP) - nothing moves until the server announces READY`); `cmd/safe_stop` keep working. With the motion extension on, any announcement but a clear `READY` also cancels the Nav2 or MoveIt goal in progress, and so do `cmd/safe_stop` and an abort of `cmd/job`. With an extension that can move something, a stop that begins also calls the safe stop service (when `abort_calls_safe_stop` is on) and the fleet extension sends an ABORT to every vehicle; `HYDRA_UMC_ROS2_GLOBAL_STOP_SAFE_STOP=0` leaves it at cancelling the goals. Only a `READY` message ends it. The announcement is read although it is retained: it is the state, not a replayed command. When the broker is lost the bridge keeps the last state it heard; a bridge that has not heard the topic yet is left as it was, unless `HYDRA_UMC_ROS2_GLOBAL_STOP_STRICT` is on (it is by default with the motion or fleet extension). The cell status extension publishes every cell as OFFLINE and INHIBITED while the broker is gone. This is a refusal in software: the controller and the machine keep the last word, and the contract adds a stop, it never removes one. Tested against a real broker (`tests/test_global_stop_broker.py`); never run with the real server.

## Running it as a service

`python -m hydra_umc_bridge_ros2 --config docs/deploy/bridge.json` (command `hydra-umc-bridge-ros2` once installed) creates the rclpy node, spins it on an executor in the background and serves the MQTT topics; `--check` validates the configuration and exits. `docs/deploy/hydra_umc_bridge_ros2.launch.py` starts the same process with the parameter file `docs/deploy/bridge_params.yaml` (`ros2 launch docs/deploy/hydra_umc_bridge_ros2.launch.py`), and `docs/deploy/hydra-umc-bridge-ros2.service` is the systemd unit (runs as an unprivileged user, restarts on failure, reads the secrets from files). The values are in `docs/deploy/bridge.json`; the ROS parameters `observed_max_age_s` and `abort_calls_safe_stop` can override them from a ROS parameter file.

**Where the configuration lives on the device.** The unit `docs/deploy/hydra-umc-bridge-ros2.service` runs as the account `hydra-umc`, which cannot enter the shared `/etc/hydra-umc` (mode 0750, group of the agent), so it asks systemd for a directory of its own, `/etc/hydra-umc-bridge-ros2` (`ConfigurationDirectory=`, mode 0750), and reads `bridge-ros2.json` and `bridge-ros2-params.yaml` from there. `--prepare-config` (the first `ExecStartPre`, run as root) sets that directory to mode 0750 with the group of the service and copies the two files of the earlier place into it once; it never overwrites, never deletes the old file and exits 0 whether it copied, kept or found nothing. `--check-access` (the second `ExecStartPre`, run as the service account) opens both files and, when it cannot, prints the first directory the account cannot enter or the file it cannot read and exits 2, so the service does not start; an installer runs the same command before it stops a running service. A configuration file behind a directory the account cannot enter is an error, never the defaults. The shared `/etc/hydra-umc` is never changed.

**The machine state expires.** The last state heard on `/hydra_umc/machine_state` counts for `node.observed_max_age_s` seconds (2 by default; 0 switches the limit off, `HYDRA_UMC_ROS2_OBSERVED_MAX_AGE_S` sets it when the bridge is built by hand). The publisher of the state must therefore repeat it as a heartbeat at least that often; a publisher that dies after saying `IDLE` is no longer believed and every productive job is refused as `OFFLINE`. Another node of the same ROS domain publishing on that topic is not stopped by the bridge: that needs SROS2 (DDS security with permissions that let only the machine node publish on it) in the real deployment, which is a configuration of ROS 2 and cannot be proved without it.

**The interface package is built and checked in a container.** The workflow "ROS 2 bench" builds `interfaces/hydra_umc_interfaces` with colcon in a ROS 2 container and runs `tests/ros2/`, which compares the generated types with the contract files, exercises a real node, the state topic with its expiry, the safe-stop service, the entry point and its parameter file. A container with nodes of its own is not a robot.

## A job whose first attempt left no answer

A job key is handled once. When a key was claimed but no answer was stored (the bridge stopped between the claim and the answer), the repeat of that key is refused with a reason that says the key was already handled and no answer was stored for it, and the job is never run again. With `HYDRA_UMC_ROS2_IN_DOUBT_CONSULT=1` (default off) the bridge instead answers the repeat with what the system reports now, with `in_doubt: true` and `forwarded: false`: on `cmd/job` the machine state read from the ROS 2 state topic (`machine_state`); in the fleet extension the state of the vehicle named by the job (`machine_state` and `vehicle`); in the Nav2 and MoveIt extensions the machine state and `goal_running`, which says whether the goal of that very job is still running. The reading is stored under the key, so a further repeat gets the same answer. It is a reading, not a decision: the gate is not asked again, no goal is sent or cancelled, nothing is forwarded and `allowed` stays `false`. A state that was never heard or is too old to count, an AMR bridge that never published its state, and a vehicle that is not in the fleet list leave the repeat refused. Exercised without ROS 2 only.

## Signed commands

Off by default. With `HYDRA_UMC_ROS2_SIGNED_COMMANDS=yes` every `cmd/job` (an ABORT too) must carry a signature and an expiry, as `docs/BRIDGE_CONTRACT.md` of HYDRA-UMC-SDK describes; the key is in `HYDRA_UMC_ROS2_COMMAND_KEY_FILE` (at least 32 characters, mode 600), and `HYDRA_UMC_ROS2_COMMAND_MAX_SKEW_MS` and `HYDRA_UMC_ROS2_COMMAND_MAX_EXPIRES_MS` set the limits. Without a usable key the bridge does not start. Whoever sends jobs has to sign them before this is switched on.

## Hardware acceptance gate

Before deploying an adapter: select the ROS 2 distribution and middleware, document namespaces/types/QoS, bind authenticated robot identity, verify stale/disconnected-state behavior, test abort independently, and perform bench/HIL validation. The native ROS controller remains responsible for motion safety.

## Optional extensions

Feeds and commands that connect the bridge to more of ROS 2 are optional modules, all off by default and switched on in the `extensions` object of the configuration: see `EXTENSIONS.md`.
