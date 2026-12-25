import contextlib
import datetime
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from openpilot.system.updated import updated


class _StopLoop(Exception):
  pass


class _FakeParams:
  def __init__(self, initial: dict[str, Any] | None = None):
    self.store: dict[str, Any] = dict(initial or {})

  def get(self, key: str, block: bool = False, return_default: bool = False) -> Any:
    if key in self.store:
      return self.store[key]
    if return_default and key in ("UptimeOnroad", "RouteCount", "LastUpdateUptimeOnroad", "LastUpdateRouteCount"):
      return 0
    return None

  def get_bool(self, key: str, block: bool = False) -> bool:
    return bool(self.store.get(key, False))

  def put(self, key: str, val: Any, block: bool = False) -> None:
    self.store[key] = val

  def put_bool(self, key: str, val: bool, block: bool = False) -> None:
    self.store[key] = bool(val)

  def remove(self, key: str) -> None:
    self.store.pop(key, None)


def _git(cwd: str, *args: str) -> str:
  env = dict(os.environ)
  env.setdefault("GIT_AUTHOR_NAME", "test")
  env.setdefault("GIT_AUTHOR_EMAIL", "test@example.com")
  env.setdefault("GIT_COMMITTER_NAME", "test")
  env.setdefault("GIT_COMMITTER_EMAIL", "test@example.com")
  return subprocess.check_output(["git", *args], cwd=cwd, env=env, stderr=subprocess.STDOUT, text=True).strip()


class TestAgnosUpdateNeeded(unittest.TestCase):
  def test_returns_false_when_not_agnos(self) -> None:
    with (
      patch.object(updated, "AGNOS", False),
      patch.object(updated, "run") as mock_run,
    ):
      self.assertFalse(updated.agnos_update_needed())
      mock_run.assert_not_called()

  def test_returns_false_when_versions_match(self) -> None:
    with tempfile.TemporaryDirectory() as merged:
      Path(os.path.join(merged, "launch_env.sh")).write_text('export AGNOS_VERSION="12.0"\n')
      with (
        patch.object(updated, "AGNOS", True),
        patch.object(updated, "OVERLAY_MERGED", merged),
        patch.object(updated.HARDWARE, "get_os_version", return_value="12.0"),
      ):
        self.assertFalse(updated.agnos_update_needed())

  def test_returns_true_when_versions_differ(self) -> None:
    with tempfile.TemporaryDirectory() as merged:
      Path(os.path.join(merged, "launch_env.sh")).write_text('export AGNOS_VERSION="12.1"\n')
      with (
        patch.object(updated, "AGNOS", True),
        patch.object(updated, "OVERLAY_MERGED", merged),
        patch.object(updated.HARDWARE, "get_os_version", return_value="12.0"),
      ):
        self.assertTrue(updated.agnos_update_needed())


class TestUpdaterNeedsFetch(unittest.TestCase):
  def _make_updater(self, params: _FakeParams, branches: dict[str, str]) -> updated.Updater:
    with patch.object(updated, "Params", return_value=params):
      updater = updated.Updater()
    updater.branches.update(branches)
    return updater

  def test_up_to_date_returns_false(self) -> None:
    with tempfile.TemporaryDirectory() as tmp:
      basedir = os.path.join(tmp, "basedir")
      merged = os.path.join(tmp, "merged")
      finalized = os.path.join(tmp, "finalized")
      os.makedirs(basedir)
      os.makedirs(merged)
      os.makedirs(finalized)

      params = _FakeParams({"UpdaterTargetBranch": "master"})
      updater = self._make_updater(params, {"master": "aaa111"})

      with (
        patch.object(updated, "BASEDIR", basedir),
        patch.object(updated, "OVERLAY_MERGED", merged),
        patch.object(updated, "FINALIZED", finalized),
        patch.object(updated, "agnos_update_needed", return_value=False),
        patch.object(updater, "get_branch", return_value="master"),
        patch.object(updater, "get_commit_hash", return_value="aaa111"),
      ):
        self.assertFalse(updater.needs_fetch())

  def test_remote_commit_update_returns_true(self) -> None:
    with tempfile.TemporaryDirectory() as tmp:
      merged = os.path.join(tmp, "merged")
      os.makedirs(merged)

      params = _FakeParams({"UpdaterTargetBranch": "master"})
      updater = self._make_updater(params, {"master": "bbb222"})

      with (
        patch.object(updated, "OVERLAY_MERGED", merged),
        patch.object(updated, "agnos_update_needed", return_value=False),
        patch.object(updater, "get_branch", return_value="master"),
        patch.object(updater, "get_commit_hash", return_value="aaa111"),
      ):
        self.assertTrue(updater.needs_fetch())

  def test_target_branch_switch_returns_true(self) -> None:
    with tempfile.TemporaryDirectory() as tmp:
      merged = os.path.join(tmp, "merged")
      os.makedirs(merged)

      params = _FakeParams({"UpdaterTargetBranch": "nightly"})
      updater = self._make_updater(params, {"master": "aaa111", "nightly": "aaa111"})

      with (
        patch.object(updated, "OVERLAY_MERGED", merged),
        patch.object(updated, "agnos_update_needed", return_value=False),
        patch.object(updater, "get_branch", return_value="master"),
        patch.object(updater, "get_commit_hash", return_value="aaa111"),
      ):
        self.assertTrue(updater.needs_fetch())

  def test_missing_target_branch_returns_true(self) -> None:
    with tempfile.TemporaryDirectory() as tmp:
      merged = os.path.join(tmp, "merged")
      os.makedirs(merged)

      params = _FakeParams({"UpdaterTargetBranch": "deleted-branch"})
      updater = self._make_updater(params, {"master": "aaa111"})

      with (
        patch.object(updated, "OVERLAY_MERGED", merged),
        patch.object(updated, "agnos_update_needed", return_value=False),
        patch.object(updater, "get_branch", return_value="master"),
        patch.object(updater, "get_commit_hash", return_value="aaa111"),
      ):
        self.assertTrue(updater.needs_fetch())

  def test_basedir_mismatch_without_consistent_flag_returns_true(self) -> None:
    with tempfile.TemporaryDirectory() as tmp:
      basedir = os.path.join(tmp, "basedir")
      merged = os.path.join(tmp, "merged")
      finalized = os.path.join(tmp, "finalized")
      os.makedirs(basedir)
      os.makedirs(merged)
      os.makedirs(finalized)

      params = _FakeParams({"UpdaterTargetBranch": "master"})
      updater = self._make_updater(params, {"master": "bbb222"})

      def fake_hash(path: str = merged) -> str:
        return "aaa111" if path == basedir else "bbb222"

      with (
        patch.object(updated, "BASEDIR", basedir),
        patch.object(updated, "OVERLAY_MERGED", merged),
        patch.object(updated, "FINALIZED", finalized),
        patch.object(updated, "agnos_update_needed", return_value=False),
        patch.object(updater, "get_branch", return_value="master"),
        patch.object(updater, "get_commit_hash", side_effect=fake_hash),
      ):
        self.assertFalse(updater.update_available)
        self.assertFalse(updater.update_ready)
        self.assertTrue(updater.needs_fetch())

  def test_basedir_mismatch_with_consistent_flag_returns_false(self) -> None:
    with tempfile.TemporaryDirectory() as tmp:
      basedir = os.path.join(tmp, "basedir")
      merged = os.path.join(tmp, "merged")
      finalized = os.path.join(tmp, "finalized")
      os.makedirs(basedir)
      os.makedirs(merged)
      os.makedirs(finalized)
      Path(os.path.join(finalized, ".overlay_consistent")).touch()

      params = _FakeParams({"UpdaterTargetBranch": "master"})
      updater = self._make_updater(params, {"master": "bbb222"})

      def fake_hash(path: str = merged) -> str:
        return "aaa111" if path == basedir else "bbb222"

      with (
        patch.object(updated, "BASEDIR", basedir),
        patch.object(updated, "OVERLAY_MERGED", merged),
        patch.object(updated, "FINALIZED", finalized),
        patch.object(updated, "agnos_update_needed", return_value=False),
        patch.object(updater, "get_branch", return_value="master"),
        patch.object(updater, "get_commit_hash", side_effect=fake_hash),
      ):
        self.assertFalse(updater.update_available)
        self.assertTrue(updater.update_ready)
        self.assertFalse(updater.needs_fetch())

  def test_agnos_mismatch_returns_true(self) -> None:
    with tempfile.TemporaryDirectory() as tmp:
      basedir = os.path.join(tmp, "basedir")
      merged = os.path.join(tmp, "merged")
      finalized = os.path.join(tmp, "finalized")
      os.makedirs(basedir)
      os.makedirs(merged)
      os.makedirs(finalized)

      params = _FakeParams({"UpdaterTargetBranch": "master"})
      updater = self._make_updater(params, {"master": "aaa111"})

      with (
        patch.object(updated, "BASEDIR", basedir),
        patch.object(updated, "OVERLAY_MERGED", merged),
        patch.object(updated, "FINALIZED", finalized),
        patch.object(updated, "agnos_update_needed", return_value=True),
        patch.object(updater, "get_branch", return_value="master"),
        patch.object(updater, "get_commit_hash", return_value="aaa111"),
      ):
        self.assertTrue(updater.needs_fetch())


class TestUpdatedMainLoop(unittest.TestCase):
  def _setup_repos(self, tmp: str, agnos_version: str = "12.0") -> dict[str, str]:
    origin = os.path.join(tmp, "origin.git")
    basedir = os.path.join(tmp, "basedir")
    staging = os.path.join(tmp, "staging")
    merged = os.path.join(staging, "merged")
    finalized = os.path.join(staging, "finalized")
    lock_file = os.path.join(tmp, "updated.lock")
    os.makedirs(staging, exist_ok=True)

    _git(tmp, "init", "--bare", "-b", "master", origin)
    _git(tmp, "clone", origin, basedir)
    os.makedirs(os.path.join(basedir, "openpilot", "common"), exist_ok=True)
    Path(os.path.join(basedir, "openpilot", "common", "version.h")).write_text('#define COMMA_VERSION "0.9.9"\n')
    Path(os.path.join(basedir, "RELEASES.md")).write_text("Version 0.9.9\n\nEarlier notes\n")
    Path(os.path.join(basedir, "launch_env.sh")).write_text(f'export AGNOS_VERSION="{agnos_version}"\n')
    _git(basedir, "add", ".")
    _git(basedir, "commit", "-m", "initial commit")
    _git(basedir, "push", "-u", "origin", "master")

    shutil.copytree(basedir, merged, symlinks=True)
    shutil.copytree(basedir, finalized, symlinks=True)

    return {
      "origin": origin,
      "basedir": basedir,
      "staging": staging,
      "merged": merged,
      "finalized": finalized,
      "lock_file": lock_file,
    }

  def _push_new_commit(self, tmp: str, origin: str, branch: str = "master", filename: str = "change.txt", content: str = "v2\n") -> str:
    work = os.path.join(tmp, f"work_{branch}_{filename}")
    _git(tmp, "clone", origin, work)
    if branch != "master":
      _git(work, "checkout", "-b", branch)
    Path(os.path.join(work, filename)).write_text(content)
    _git(work, "add", filename)
    _git(work, "commit", "-m", f"update {branch}")
    _git(work, "push", "-u", "origin", branch)
    return _git(work, "rev-parse", "HEAD")

  def _run_one_cycle(
    self,
    repos: dict[str, str],
    params: _FakeParams,
    user_request: int = updated.UserRequest.NONE,
    agnos: bool = False,
    os_version: str = "12.0",
    mock_fetch: bool = False,
  ) -> dict[str, Any]:
    counters = {
      "fetch_calls": 0,
      "fetch_subprocesses": 0,
      "finalize_subprocesses": 0,
      "rmtree": 0,
      "copytree": 0,
      "sync": 0,
    }
    in_phase: dict[str, str | None] = {"name": None}

    orig_fetch = updated.Updater.fetch_update
    orig_finalize = updated.finalize_update
    orig_run = updated.run
    orig_rmtree: Any = shutil.rmtree
    orig_copytree: Any = shutil.copytree
    orig_sync = os.sync

    def wrapped_fetch(self_updater: updated.Updater) -> None:
      counters["fetch_calls"] += 1
      if mock_fetch:
        return
      prev = in_phase["name"]
      in_phase["name"] = "fetch"
      try:
        orig_fetch(self_updater)
      finally:
        in_phase["name"] = prev

    def wrapped_finalize() -> None:
      prev = in_phase["name"]
      in_phase["name"] = "finalize"
      try:
        orig_finalize()
      finally:
        in_phase["name"] = prev

    def wrapped_run(cmd: list[str], cwd: str | None = None) -> str:
      if in_phase["name"] == "fetch":
        counters["fetch_subprocesses"] += 1
      elif in_phase["name"] == "finalize":
        counters["finalize_subprocesses"] += 1
      return orig_run(cmd, cwd)

    def wrapped_rmtree(*args: Any, **kwargs: Any) -> Any:
      if in_phase["name"] in ("fetch", "finalize"):
        counters["rmtree"] += 1
      return orig_rmtree(*args, **kwargs)

    def wrapped_copytree(*args: Any, **kwargs: Any) -> Any:
      if in_phase["name"] in ("fetch", "finalize"):
        counters["copytree"] += 1
      return orig_copytree(*args, **kwargs)

    def wrapped_sync() -> None:
      if in_phase["name"] in ("fetch", "finalize"):
        counters["sync"] += 1
      orig_sync()

    sleep_calls: list[float] = []

    class FakeWaitHelper:
      def __init__(self) -> None:
        self.ready_event = updated.threading.Event()
        self.user_request = updated.UserRequest.NONE

      def sleep(self, t: float) -> None:
        sleep_calls.append(t)
        if len(sleep_calls) == 1:
          self.user_request = user_request
        else:
          raise _StopLoop()

    patches = [
      patch.object(updated, "BASEDIR", repos["basedir"]),
      patch.object(updated, "STAGING_ROOT", repos["staging"]),
      patch.object(updated, "OVERLAY_MERGED", repos["merged"]),
      patch.object(updated, "FINALIZED", repos["finalized"]),
      patch.object(updated, "LOCK_FILE", repos["lock_file"]),
      patch.object(updated, "OVERLAY_INIT", Path(os.path.join(repos["basedir"], ".overlay_init"))),
      patch.object(updated, "AGNOS", agnos),
      patch.object(updated.HARDWARE, "get_os_version", return_value=os_version),
      patch.object(updated, "Params", return_value=params),
      patch.object(updated, "WaitTimeHelper", FakeWaitHelper),
      patch.object(updated, "init_overlay", return_value=None),
      patch.object(updated, "system_time_valid", return_value=True),
      patch.object(updated, "set_offroad_alert", return_value=None),
      patch.object(updated.os, "setpgrp", return_value=None),
      patch.object(updated.Updater, "fetch_update", wrapped_fetch),
      patch.object(updated, "finalize_update", wrapped_finalize),
      patch.object(updated, "run", wrapped_run),
      patch.object(updated.shutil, "rmtree", wrapped_rmtree),
      patch.object(updated.shutil, "copytree", wrapped_copytree),
      patch.object(updated.os, "sync", wrapped_sync),
    ]
    with contextlib.ExitStack() as stack:
      for p in patches:
        stack.enter_context(p)
      try:
        updated.main()
      except _StopLoop:
        pass

    return counters

  def test_up_to_date_cycle_skips_fetch_and_preserves_params(self) -> None:
    with tempfile.TemporaryDirectory() as tmp:
      repos = self._setup_repos(tmp)
      params = _FakeParams({
        "InstallDate": datetime.datetime(2026, 1, 1),
        "NetworkMetered": False,
        "UpdaterTargetBranch": "master",
      })

      counters = self._run_one_cycle(repos, params)

      self.assertEqual(counters["fetch_calls"], 0)
      self.assertEqual(counters["fetch_subprocesses"], 0)
      self.assertEqual(counters["finalize_subprocesses"], 0)
      self.assertEqual(counters["rmtree"], 0)
      self.assertEqual(counters["copytree"], 0)
      self.assertEqual(counters["sync"], 0)
      self.assertFalse(Path(os.path.join(repos["finalized"], ".overlay_consistent")).is_file())
      self.assertFalse(params.get_bool("UpdateAvailable"))
      self.assertFalse(params.get_bool("UpdaterFetchAvailable"))
      self.assertEqual(params.get("UpdateFailedCount"), 0)
      self.assertEqual(params.get("UpdaterState"), "idle")
      self.assertIsNotNone(params.get("LastUpdateTime"))
      self.assertIsNone(params.get("UpdaterLastFetchTime"))

  def test_remote_commit_update_triggers_fetch(self) -> None:
    with tempfile.TemporaryDirectory() as tmp:
      repos = self._setup_repos(tmp)
      self._push_new_commit(tmp, repos["origin"], branch="master")
      params = _FakeParams({
        "InstallDate": datetime.datetime(2026, 1, 1),
        "NetworkMetered": False,
        "UpdaterTargetBranch": "master",
      })

      counters = self._run_one_cycle(repos, params)

      self.assertEqual(counters["fetch_calls"], 1)
      self.assertTrue(Path(os.path.join(repos["finalized"], ".overlay_consistent")).is_file())
      self.assertTrue(params.get_bool("UpdateAvailable"))
      self.assertFalse(params.get_bool("UpdaterFetchAvailable"))
      self.assertEqual(params.get("UpdateFailedCount"), 0)
      self.assertEqual(params.get("UpdaterState"), "idle")
      self.assertIsNotNone(params.get("UpdaterLastFetchTime"))

  def test_target_branch_switch_triggers_fetch(self) -> None:
    with tempfile.TemporaryDirectory() as tmp:
      repos = self._setup_repos(tmp)
      self._push_new_commit(tmp, repos["origin"], branch="nightly")
      params = _FakeParams({
        "InstallDate": datetime.datetime(2026, 1, 1),
        "NetworkMetered": False,
        "UpdaterTargetBranch": "nightly",
      })

      counters = self._run_one_cycle(repos, params)

      self.assertEqual(counters["fetch_calls"], 1)
      self.assertTrue(Path(os.path.join(repos["finalized"], ".overlay_consistent")).is_file())
      self.assertTrue(params.get_bool("UpdateAvailable"))
      self.assertIsNotNone(params.get("UpdaterLastFetchTime"))

  def test_basedir_mismatch_recovers_staged_update(self) -> None:
    with tempfile.TemporaryDirectory() as tmp:
      repos = self._setup_repos(tmp)
      self._push_new_commit(tmp, repos["origin"], branch="master")
      # Simulate OVERLAY_MERGED already having the new commit while BASEDIR is still old
      # and FINALIZED/.overlay_consistent was cleared on startup.
      _git(repos["merged"], "fetch", "origin", "master")
      _git(repos["merged"], "reset", "--hard", "FETCH_HEAD")

      params = _FakeParams({
        "InstallDate": datetime.datetime(2026, 1, 1),
        "NetworkMetered": False,
        "UpdaterTargetBranch": "master",
      })

      counters = self._run_one_cycle(repos, params)

      self.assertEqual(counters["fetch_calls"], 1)
      self.assertTrue(Path(os.path.join(repos["finalized"], ".overlay_consistent")).is_file())
      self.assertTrue(params.get_bool("UpdateAvailable"))
      self.assertIsNotNone(params.get("UpdaterLastFetchTime"))

  def test_agnos_mismatch_triggers_fetch(self) -> None:
    with tempfile.TemporaryDirectory() as tmp:
      repos = self._setup_repos(tmp, agnos_version="12.1")
      params = _FakeParams({
        "InstallDate": datetime.datetime(2026, 1, 1),
        "NetworkMetered": False,
        "UpdaterTargetBranch": "master",
      })

      counters = self._run_one_cycle(repos, params, agnos=True, os_version="12.0", mock_fetch=True)

      self.assertEqual(counters["fetch_calls"], 1)
      self.assertIsNotNone(params.get("UpdaterLastFetchTime"))

  def test_user_requested_fetch_overrides_up_to_date_gate(self) -> None:
    with tempfile.TemporaryDirectory() as tmp:
      repos = self._setup_repos(tmp)
      params = _FakeParams({
        "InstallDate": datetime.datetime(2026, 1, 1),
        "NetworkMetered": False,
        "UpdaterTargetBranch": "master",
      })

      counters = self._run_one_cycle(repos, params, user_request=updated.UserRequest.FETCH)

      self.assertEqual(counters["fetch_calls"], 1)
      self.assertIsNotNone(params.get("UpdaterLastFetchTime"))
      self.assertEqual(params.get("UpdateFailedCount"), 0)
      self.assertEqual(params.get("UpdaterState"), "idle")

  def test_metered_network_and_user_check_skip_even_with_pending_update(self) -> None:
    with tempfile.TemporaryDirectory() as tmp:
      repos = self._setup_repos(tmp)
      self._push_new_commit(tmp, repos["origin"], branch="master")

      # Metered and not timed out -> skips fetch
      metered_params = _FakeParams({
        "InstallDate": datetime.datetime(2026, 1, 1),
        "NetworkMetered": True,
        "UpdaterTargetBranch": "master",
        "UpdaterLastFetchTime": datetime.datetime.now(datetime.UTC).replace(tzinfo=None),
      })
      metered_counters = self._run_one_cycle(repos, metered_params)
      self.assertEqual(metered_counters["fetch_calls"], 0)
      self.assertTrue(metered_params.get_bool("UpdaterFetchAvailable"))

      # Explicit UserRequest.CHECK -> skips fetch
      check_params = _FakeParams({
        "InstallDate": datetime.datetime(2026, 1, 1),
        "NetworkMetered": False,
        "UpdaterTargetBranch": "master",
      })
      check_counters = self._run_one_cycle(repos, check_params, user_request=updated.UserRequest.CHECK)
      self.assertEqual(check_counters["fetch_calls"], 0)
      self.assertTrue(check_params.get_bool("UpdaterFetchAvailable"))
      self.assertIsNone(check_params.get("UpdaterLastFetchTime"))


if __name__ == "__main__":
  unittest.main()
