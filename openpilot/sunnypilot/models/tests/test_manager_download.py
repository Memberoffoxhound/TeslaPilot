# Ported from sunnypilot, see LICENSE.sunnypilot.
# Chestnut slot only.

import asyncio
import concurrent.futures
import contextlib
import dataclasses
import errno
import hashlib
import http.server
import math
import os
import random
import re
import shutil
import subprocess
from pathlib import Path
import requests
import tempfile
import threading
import time
import unittest
from typing import Any
from unittest import mock

from openpilot.cereal import custom
from openpilot.common.basedir import BASEDIR
from openpilot.common.test import OpenpilotTestCase
from openpilot.sunnypilot.models import manager as manager_module
from openpilot.sunnypilot.models.fetcher import ModelFetcher, ModelParser, get_cached_bundles
from openpilot.sunnypilot.models import helpers
from openpilot.sunnypilot.models.helpers import (ACTIVE_BUNDLE_KEYS, get_active_bundle, get_active_source, get_selected_bundle,
                                                  resolve_bundle_by_ref, validate_active_bundles)
from openpilot.sunnypilot.models.model_name import DEFAULT_BIG_MODEL_REF, DEFAULT_BIG_MODEL_SHA256
from openpilot.sunnypilot.models.manager import DownloadCancelled, ModelManagerSP

# the model manager's catalog as fetched, never jetlink's list in its place
# (jetlink_adapter.big_catalog): that depends on the checkout and reaches the network
_catalog_as_fetched = mock.patch("openpilot.selfdrive.jetlink_adapter.lists_big_models", return_value=False)


def setUpModule():
  _catalog_as_fetched.start()


def tearDownModule():
  _catalog_as_fetched.stop()

FILE_NAME = 'driving_test_tinygrad.pkl'
# fixed-seed random bytes: every piece differs, so a misplaced piece changes the file
WHOLE_BODY = random.Random(0).randbytes(10_240)
PIECE_SIZE = 1000  # bytes per test piece -> 11 pieces, the last one short
NUM_PIECES = math.ceil(len(WHOLE_BODY) / PIECE_SIZE)


def sha256(data: bytes) -> str:
  return hashlib.sha256(data).hexdigest()


def piece_range(index: int) -> tuple[int, int]:
  start = index * PIECE_SIZE
  return start, min(start + PIECE_SIZE, len(WHOLE_BODY)) - 1


@dataclasses.dataclass
class ServerState:
  request_ranges: list[tuple[int, int] | None] = dataclasses.field(default_factory=list)  # None: no (honored) Range header
  request_encodings: list[str | None] = dataclasses.field(default_factory=list)  # Accept-Encoding of every request
  fail_ranges: dict[tuple[int, int], int] = dataclasses.field(default_factory=dict)  # range -> HTTP status, every time
  fail_times: dict[tuple[int, int], int] = dataclasses.field(default_factory=dict)  # range -> how many more requests 503
  short_once: set[tuple[int, int]] = dataclasses.field(default_factory=set)  # ranges whose first answer is cut short
  stall_ranges: set[tuple[int, int]] = dataclasses.field(default_factory=set)
  stall_event: threading.Event | None = None
  stall_released_by_event: bool | None = None
  support_ranges: bool = True
  corrupt: bool = False
  drip: float = 0.0  # seconds between single bytes
  hang: threading.Event | None = None  # hold every response before its headers
  stop: threading.Event = dataclasses.field(default_factory=threading.Event)


class DownloadHandler(http.server.BaseHTTPRequestHandler):
  state = ServerState()

  def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
    pass

  def do_GET(self):
    state = self.state
    if state.hang is not None and self.headers.get('Range') != 'bytes=0-0':
      state.hang.wait(timeout=10)  # the probe answers, the piece reads hang
    body = WHOLE_BODY
    if state.corrupt:
      # flip every bit of one mid-file byte: same size, so only the hash check can catch it
      body = body[:5000] + bytes([body[5000] ^ 0xFF]) + body[5001:]

    rng = None
    match = re.fullmatch(r'bytes=(\d+)-(\d+)', self.headers.get('Range', ''))
    if match and state.support_ranges:
      rng = (int(match.group(1)), int(match.group(2)))
    state.request_ranges.append(rng)
    state.request_encodings.append(self.headers.get('Accept-Encoding'))

    if rng is not None:
      status = state.fail_ranges.get(rng)
      if status is None and state.fail_times.get(rng, 0) > 0:
        state.fail_times[rng] -= 1
        status = 503
      if status is not None:
        self.send_response(status)
        self.end_headers()
        return

    if rng is None:
      payload = body
      self.send_response(200)
    else:
      start, end = rng
      payload = body[start:end + 1]
      self.send_response(206)
      self.send_header('Content-Range', f'bytes {start}-{end}/{len(body)}')
      if rng in state.short_once:
        state.short_once.discard(rng)
        payload = payload[:100]
    self.send_header('Content-Length', str(len(payload)))
    self.end_headers()

    if rng in state.stall_ranges:
      # write a little, then hold the connection until the test releases it
      self.wfile.write(payload[:100])
      self.wfile.flush()
      if state.stall_event is not None:
        state.stall_released_by_event = state.stall_event.wait(timeout=5)
      self.wfile.write(payload[100:])
    elif state.drip:
      with contextlib.suppress(OSError):
        for i in range(len(payload)):
          if state.stop.wait(state.drip):
            break
          self.wfile.write(payload[i:i + 1])
          self.wfile.flush()
    else:
      self.wfile.write(payload)


@contextlib.contextmanager
def threaded_server(handler):
  server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), handler)
  thread = threading.Thread(target=server.serve_forever)
  thread.start()
  try:
    yield f'http://127.0.0.1:{server.server_port}'
  finally:
    server.shutdown()
    server.server_close()
    thread.join()


class InlineExecutor(concurrent.futures.Executor):
  def submit(self, fn, /, *args, **kwargs):
    future: concurrent.futures.Future = concurrent.futures.Future()
    future.set_result(fn(*args, **kwargs))  # the piece lands before the reporter starts
    return future


class ManagerDownloadTestBase(OpenpilotTestCase):
  def setUp(self):
    super().setUp()
    self.server = DownloadHandler.state = ServerState()
    self.base_url = self.enterContext(threaded_server(DownloadHandler))

    self._tmp = tempfile.TemporaryDirectory()
    self.addCleanup(self._tmp.cleanup)
    self.dest = self._tmp.name

    for name, value in (('PIECE_SIZE', PIECE_SIZE), ('REPORT_INTERVAL', 0.05), ('PIECE_BACKOFF', 0.01), ('SPEED_FLOOR', 100)):
      self.enterContext(mock.patch.object(manager_module, name, value))

    self.reported: list[float] = []
    self.reported_statuses: list[int] = []

    self.manager = ModelManagerSP.__new__(ModelManagerSP)
    self.params = self.manager.params = mock.MagicMock()
    self.params.get.return_value = b'0'  # not cancelled
    self.manager._download_ref = b'0'
    self.pm = self.manager.pm = mock.MagicMock()
    self.pm.send.side_effect = self._record_progress
    self.manager.selected_bundle = None
    self.manager.active_bundle = None
    self.manager.available_models = []
    self.manager.chestnut_present = False
    self.manager._block_size = 256
    self.manager._download_start_times = {}
    self.manager._big_files_checked = set()
    self.manager.chestnut_seen = False
    self.manager.online = True
    self.manager._chestnut_alerts = dict.fromkeys(manager_module.CHESTNUT_ALERTS, False)
    self.alerts = self.enterContext(mock.patch.object(manager_module, 'set_offroad_alert'))

  def _record_progress(self, *args) -> None:
    artifact = getattr(self, 'artifact', None)
    if artifact is not None:
      self.reported.append(float(artifact.downloadProgress.progress))
      status = artifact.downloadProgress.status
      self.reported_statuses.append(getattr(status, 'raw', status))  # .raw: _DynamicEnum equals its int but does not hash like it

  def make_artifact(self):
    bundle = custom.ModelManagerSP.ModelBundle.new_message()
    bundle.init('models', 1)
    artifact = bundle.models[0].artifact
    artifact.fileName = FILE_NAME
    artifact.downloadUri.uri = self.base_url + '/' + FILE_NAME
    artifact.downloadUri.sha256 = sha256(WHOLE_BODY)
    self._bundle = bundle
    self.artifact = artifact
    return artifact

  @property
  def path(self) -> str:
    return os.path.join(self.dest, FILE_NAME)

  def piece_requests(self) -> list[tuple[int, int]]:
    return [r for r in self.server.request_ranges if r is not None and r != (0, 0)]

  def stall(self, index: int) -> threading.Event:
    self.server.stall_ranges = {piece_range(index)}
    self.server.stall_event = threading.Event()
    return self.server.stall_event

  def download_file(self):
    artifact = self.make_artifact()
    asyncio.run(self.manager._download_file(artifact.downloadUri.uri, self.path, artifact))
    return artifact

  def process_artifact(self):
    artifact = self.make_artifact()
    asyncio.run(self.manager._process_artifact(artifact, self.dest))
    return artifact

  def download_bundle(self, source: str):
    asyncio.run(self.manager._download_bundle(self._bundle, self.dest, source))

  def read_path(self) -> bytes:
    with open(self.path, 'rb') as f:
      return f.read()

  def _make_params_with_store(self):
    params = mock.MagicMock()
    store = {}

    def get(key, *args, **kwargs):
      return store.get(key, b"0")  # b"0" -> download not cancelled

    def put(key, value, *args, **kwargs):
      store[key] = value

    params.get.side_effect = get
    params.put.side_effect = put
    return params, store


class TestManagerDownload(ManagerDownloadTestBase):
  def test_download(self):
    artifact = self.download_file()
    assert self.read_path() == WHOLE_BODY
    assert sorted(self.piece_requests()) == [piece_range(i) for i in range(NUM_PIECES)], "pieces must tile the file once"
    assert self.server.request_encodings == ['identity'] * (NUM_PIECES + 1), "ranges count encoded bytes, so ask for none"
    assert self.reported and self.reported == sorted(self.reported), "progress only rises"
    assert max(self.reported) <= 99.0, "progress holds below 100 until the hash check"
    assert artifact.fileName not in self.manager._download_start_times
    assert artifact.downloadProgress.speed > 0, "a running download shows its speed"

  def test_speed_counts_bytes_landed_before_the_first_report(self):
    self.enterContext(mock.patch.object(manager_module, 'ThreadPoolExecutor', lambda max_workers: InlineExecutor()))
    artifact = self.download_file()
    assert artifact.downloadProgress.speed > 0

  def test_eta_comes_from_speed(self):
    artifact = self.make_artifact()
    self.manager._publish_progress(artifact, done_bytes=400, total=1000, speed=100)
    assert artifact.downloadProgress.eta == 6

  def test_stalled_speed_drops_to_zero(self):
    stall_event = self.stall(0)
    seen_speed = threading.Event()

    def release_once_zero(*args):
      if self.artifact.downloadProgress.speed > 0:
        seen_speed.set()
      elif seen_speed.is_set():
        stall_event.set()
    self.pm.send.side_effect = release_once_zero
    self.download_file()
    assert self.server.stall_released_by_event is True, "the stalled speed never reached exactly 0"
    assert self.artifact.downloadProgress.speed > 0, "the speed must recover once data flows again"

  def test_pieces_download_in_parallel(self):
    stall_event = self.stall(0)
    others = {piece_range(i) for i in range(1, NUM_PIECES)}

    def release_when_others_requested():
      deadline = time.monotonic() + 5
      while time.monotonic() < deadline:
        if others <= set(self.piece_requests()):
          stall_event.set()
          return
        time.sleep(0.01)

    threading.Thread(target=release_when_others_requested).start()
    self.download_file()
    assert self.server.stall_released_by_event is True, "other pieces did not download while one was stalled"

  def test_fallback_when_server_ignores_ranges(self):
    self.server.support_ranges = False
    self.download_file()
    assert self.read_path() == WHOLE_BODY
    assert self.server.request_ranges == [None, None], "expected the probe plus one whole-body request"
    assert self.server.request_encodings == ['identity', 'identity']

  def test_transient_failures_are_retried(self):
    self.server.fail_times = {piece_range(2): 1}
    self.server.short_once = {piece_range(4)}
    self.download_file()
    assert self.read_path() == WHOLE_BODY
    assert self.piece_requests().count(piece_range(2)) == 2
    assert self.piece_requests().count(piece_range(4)) == 2

  def test_permanent_failure_is_not_retried(self):
    self.server.fail_ranges = {piece_range(1): 404}
    with self.assertRaises(requests.exceptions.HTTPError):
      self.download_file()
    assert self.piece_requests().count(piece_range(1)) == 1

  def test_removing_download_ref_cancels(self):
    stall_event = self.stall(3)
    refs = iter([b"ref"])
    self.params.get.side_effect = lambda key: next(refs, None)  # removed after the first poll
    self.manager._download_ref = b"ref"

    def release_once_canceling(*args):
      # the "canceling" report comes after the cancel event is set, so the piece can't finish first
      if self.artifact.downloadProgress.canceling:
        stall_event.set()
    self.pm.send.side_effect = release_once_canceling
    with self.assertRaises(DownloadCancelled):
      self.download_file()
    assert self.server.stall_released_by_event is True, "the cancel must have caught the piece mid-transfer"
    end = piece_range(3)[1] + 1
    assert self.read_path()[end - 100:end] == bytes(100), "the cancelled piece must stop before its last bytes land"

  def test_cancel_returns_only_after_a_blocked_worker_ends(self):
    self.stall(3)  # the piece stops mid-transfer until the server's 5 s stall timeout
    refs = iter([b"ref"])
    self.params.get.side_effect = lambda key: next(refs, None)  # removed after the first poll
    self.manager._download_ref = b"ref"
    ended = []
    real = manager_module._fetch_piece
    def piece(*args):
      try:
        real(*args)
      finally:
        ended.append(time.monotonic())
    self.enterContext(mock.patch.object(manager_module, '_fetch_piece', side_effect=piece))
    with self.assertRaises(DownloadCancelled):
      self.download_file()
    returned = time.monotonic()
    assert len(ended) == NUM_PIECES
    assert max(ended) <= returned
    assert self.server.stall_released_by_event is False, "the stalled piece must have ended on its own, after the cancel"

  def test_replaced_download_ref_queues_instead_of_canceling(self):
    self.params.get.return_value = b"other-ref"
    self.manager._download_ref = b"ref"
    self.download_file()
    assert self.read_path() == WHOLE_BODY


class TestProcessArtifact(ManagerDownloadTestBase):
  def test_download_writes_only_its_slot(self):
    ds = custom.ModelManagerSP.DownloadStatus
    self.make_artifact()
    self._bundle.ref = "chestnut-ref"
    self._bundle.minimumSelectorVersion = helpers.REQUIRED_JSON_VERSION
    self.manager.params, store = self._make_params_with_store()
    self.manager.chestnut_present = True  # without one the big slot is stored without its files
    self.download_bundle("chestnut")
    assert list(ACTIVE_BUNDLE_KEYS) == ["chestnut"] and ACTIVE_BUNDLE_KEYS["chestnut"] in store
    assert self.manager.selected_bundle.status == ds.downloaded
    assert self.artifact.downloadProgress.progress == 100
    assert self.artifact.downloadProgress.eta == 0 and self.artifact.downloadProgress.speed == 0
    assert self.read_path() == WHOLE_BODY

  def test_hash_mismatch_discards_file(self):
    self.server.corrupt = True
    with self.assertRaises(ValueError):
      self.process_artifact()
    assert not os.path.isfile(self.path)
    assert self.artifact.downloadProgress.status == custom.ModelManagerSP.DownloadStatus.failed

  def test_probe_failure_moves_past_verifying(self):
    self.server.fail_ranges = {(0, 0): 404}  # the size probe
    with self.assertRaises(requests.exceptions.HTTPError):
      self.process_artifact()
    ds = custom.ModelManagerSP.DownloadStatus
    assert self.reported_statuses == [ds.verifying, ds.downloading, ds.failed]

  def test_cached_file_skips_network(self):
    with open(self.path, 'wb') as f:
      f.write(WHOLE_BODY)
    self.process_artifact()
    assert self.server.request_ranges == [], "cached file must not hit the network"
    ds = custom.ModelManagerSP.DownloadStatus
    assert self.reported_statuses == [ds.verifying, ds.cached]

  def test_cached_bundle_cancel_skips_slot_write(self):
    with open(self.path, 'wb') as f:
      f.write(WHOLE_BODY)
    self.make_artifact()
    self.manager.params, store = self._make_params_with_store()
    store["ModelManager_DownloadRef"] = None  # removed -> cancelled
    self.manager._download_ref = b"ref"
    self.manager.chestnut_present = True
    with self.assertRaises(DownloadCancelled):
      self.download_bundle("chestnut")
    assert ACTIVE_BUNDLE_KEYS["chestnut"] not in store
    assert os.path.isfile(self.path), "cancel must not delete a cached model"

  def test_download_ref_is_released_only_if_unchanged(self):
    for current, removed in ((b"new-ref", False), (b"ref", True)):
      self.params = self.manager.params = mock.MagicMock()
      self.params.get.return_value = current
      self.manager._download_ref = b"ref"
      self.manager._release_download_ref()
      assert self.params.remove.called == removed


def raw_bundle(ref: str, runner: int | None = None) -> dict:
  bundle = custom.ModelManagerSP.ModelBundle.new_message()
  bundle.ref = ref
  bundle.minimumSelectorVersion = helpers.REQUIRED_JSON_VERSION
  if runner is not None:
    bundle.runner = runner
  return bundle.to_dict()


class TestResolveBundleByRef(OpenpilotTestCase):
  def test_ref_resolves_to_its_slot(self):
    first, big = (custom.ModelManagerSP.ModelBundle(**raw_bundle(ref)) for ref in ("first", "big"))
    catalog = {"chestnut": [first, big]}
    assert resolve_bundle_by_ref("first", catalog) == (first, "chestnut")
    assert resolve_bundle_by_ref("big", catalog) == (big, "chestnut")
    assert resolve_bundle_by_ref("nope", catalog) is None


def manifest_bundle(short_name: str, ref: str, index: int = 0, is_big: bool = False) -> dict:
  return {
    "index": index,
    "short_name": short_name,
    "display_name": short_name.upper(),
    "generation": 1,
    "environment": "release",
    "runner": "tinygrad",
    "is_big": is_big,
    "minimum_selector_version": str(helpers.REQUIRED_JSON_VERSION),
    "ref": ref,
    "models": [{
      "type": "supercombo",
      "artifact": {
        "file_name": f"{short_name}.pkl",
        "download_uri": {"url": f"https://example.com/{short_name}.pkl", "sha256": DEFAULT_BIG_MODEL_SHA256 if ref == DEFAULT_BIG_MODEL_REF else "s"},
      },
    }],
  }


def manifest_params(chestnut_manifest=None):
  values = {
    "ModelManager_ModelsCache_Chestnut": chestnut_manifest or {"bundles": [manifest_bundle("big", "bbb", is_big=True)]},
    "ModelManager_LastSyncTime_Chestnut": int(time.monotonic() * 1e9),
  }
  params = mock.MagicMock()
  params.get.side_effect = values.get
  return params


class TestModelFetcher(OpenpilotTestCase):
  def refetch(self, fetcher, *bundles):
    fetched = fetcher.model_parser.parse_models({"bundles": list(bundles)})
    return mock.patch.object(fetcher, "_fetch_and_cache_models", return_value=fetched)

  def test_the_big_catalog_is_the_only_source(self):
    assert list(ModelFetcher.MODEL_SOURCES) == ["chestnut"]
    assert ModelFetcher.active_source(False) == ModelFetcher.active_source(True) == "chestnut"

  def test_unknown_source_has_no_bundles(self):
    assert ModelFetcher(mock.MagicMock()).get_bundles_for_source("bogus") == []
    assert get_cached_bundles(mock.MagicMock(), "bogus") == []
    assert get_cached_bundles(mock.MagicMock(), "qcom") == []

  def test_get_cached_bundles_reads_its_source(self):
    params = manifest_params()
    assert [b.ref for b in get_cached_bundles(params, "chestnut")] == ["bbb"]

  def test_no_sunnylink_mirror(self):
    params = mock.MagicMock()
    ModelFetcher(params)
    assert not any(c.args and c.args[0] == "ModelManager_ActiveJson" for c in params.put.call_args_list)

  def test_matching_caches_are_used_without_fetch(self):
    fetcher = ModelFetcher(manifest_params())
    with mock.patch.object(fetcher, "_fetch_and_cache_models", side_effect=AssertionError("cache should be used")):
      assert [bundle.ref for bundle in fetcher.get_bundles_for_source("chestnut")] == ["bbb"]

  def test_unusable_cache_is_refetched(self):
    stale = {**manifest_bundle("big", "aaa", is_big=True), "minimum_selector_version": "16"}  # parses to zero valid bundles
    corrupt = {"short_name": "broken"}  # missing required fields
    for cached in (stale, corrupt):
      with self.subTest(cached=cached):
        fetcher = ModelFetcher(manifest_params({"bundles": [cached]}))
        with self.refetch(fetcher, manifest_bundle("big2", "ddd", is_big=True)) as fetch:
          assert [bundle.ref for bundle in fetcher.get_bundles_for_source("chestnut")] == ["ddd"]
        fetch.assert_called_once_with("chestnut")

  def test_mismatched_cache_is_refetched_once(self):
    fetcher = ModelFetcher(manifest_params({"bundles": [manifest_bundle("small", "aaa")]}))
    with self.refetch(fetcher, manifest_bundle("small", "aaa")) as fetch:
      first = fetcher.get_bundles_for_source("chestnut")
      second = fetcher.get_bundles_for_source("chestnut")
    fetch.assert_called_once_with("chestnut")
    assert [bundle.ref for bundle in first] == [bundle.ref for bundle in second] == ["aaa"]


def ref_of(bundle) -> str | None:
  return None if bundle is None else bundle.ref


def slot_params(chestnut=None):
  params = mock.MagicMock()
  params.get.side_effect = {"ModelManager_ActiveBundleChestnut": chestnut}.get
  return params


class TestActiveBundle(OpenpilotTestCase):
  def setUp(self):
    super().setUp()
    helpers._LAST_VALIDATED_RAW.clear()

  def test_active_source(self):
    for gpu, source in ((False, "qcom"), (True, "chestnut")):
      with mock.patch("openpilot.sunnypilot.models.helpers.chestnut_present", return_value=gpu):
        assert get_active_source() == source
    for state, source in (
      ((True, False, False, True), "chestnut"),  # offroad
      ((True, False, True, False), "chestnut"),  # onroad, big model loading
      ((True, True, False, False), "chestnut"),  # onroad, big model running
      ((True, False, False, False), "qcom"),  # onroad, big model idle
      ((True, None, False, False), "qcom"),  # onroad, big model state not known yet
      ((False, False, False, True), "qcom"),  # offroad, no GPU
    ):
      chestnut, active, loading, offroad = state
      assert get_active_source(chestnut=chestnut, chestnut_active=active, chestnut_loading=loading, offroad=offroad) == source, state

  def test_active_bundle_is_the_chestnut_slot(self):
    params = slot_params(chestnut=raw_bundle("big"))
    assert ref_of(get_selected_bundle(params, "chestnut")) == "big"
    with mock.patch("openpilot.sunnypilot.models.helpers._big_files_ready", return_value=True):
      for gpu, ref in ((False, None), (True, "big")):
        with mock.patch("openpilot.sunnypilot.models.helpers.chestnut_present", return_value=gpu):
          assert ref_of(get_active_bundle(params)) == ref
    with mock.patch("openpilot.sunnypilot.models.helpers.chestnut_present", return_value=True):
      assert get_active_bundle(slot_params()) is None, "an empty slot is the bundled default"

  def test_a_pick_without_its_files_is_not_run(self):
    params = slot_params(chestnut=raw_bundle("big"))
    with mock.patch("openpilot.sunnypilot.models.helpers._big_files_ready", return_value=False):
      assert get_active_bundle(params, chestnut=True) is None
    assert ref_of(get_selected_bundle(params, "chestnut")) == "big"

  def test_empty_catalog_does_not_reset_slot(self):
    params = slot_params(chestnut=raw_bundle("big"))
    validate_active_bundles(params, {"chestnut": []})
    params.remove.assert_not_called()

  def test_a_big_slot_whose_files_are_missing_is_kept(self):
    # the files are the manager's to fetch (_fetch_big_model_files)
    big = raw_bundle("big")
    params = slot_params(chestnut=big)
    catalog = {"chestnut": [custom.ModelManagerSP.ModelBundle(**big)]}
    with mock.patch("openpilot.sunnypilot.models.helpers._bundle_is_valid_locally", return_value=False):
      cleared = validate_active_bundles(params, catalog)
    params.remove.assert_not_called()
    assert cleared == {}

  def test_a_pick_gone_from_the_catalog_is_cleared(self):
    params = slot_params(chestnut=raw_bundle("gone"))
    catalog = {"chestnut": [custom.ModelManagerSP.ModelBundle(**raw_bundle("other"))]}
    cleared = validate_active_bundles(params, catalog)
    params.remove.assert_called_once_with("ModelManager_ActiveBundleChestnut")
    assert cleared == {"chestnut": raw_bundle("gone")}, "the cleared pick goes back to carry_over_picks"


class TestBigModelSlotWithoutChestnut(ManagerDownloadTestBase):
  # the big-model slot is a choice for whichever hardware runs it; see
  # ModelManagerSP._fetch_big_model_files for the rule under test

  @staticmethod
  def _big_bundle(ref: str = "big") -> custom.ModelManagerSP.ModelBundle:
    return ModelParser.parse_models({"bundles": [manifest_bundle(ref, ref, is_big=True)]})[0]

  def test_no_chestnut_stores_the_slot_without_fetching(self):
    self.manager.chestnut_present = False
    statuses = []

    def report():
      statuses.append(self.manager.selected_bundle.status)
    with mock.patch.object(self.manager, '_process_artifact', new=mock.AsyncMock()) as fetch, \
         mock.patch.object(self.manager, '_report_status', side_effect=report):
      self.manager.download(self._big_bundle(), self.dest, "chestnut")
    fetch.assert_not_called()
    # never said to be downloading: nothing is fetched, and with no files the
    # mici panel would divide a download's progress by zero
    assert statuses == [custom.ModelManagerSP.DownloadStatus.downloaded]
    stored = [c for c in self.manager.params.put.call_args_list if c.args[0] == ACTIVE_BUNDLE_KEYS["chestnut"]]
    assert len(stored) == 1 and stored[0].args[1]["ref"] == "big"

  def test_a_chestnut_still_fetches_the_files(self):
    self.manager.chestnut_present = True
    with mock.patch.object(self.manager, '_process_artifact', new=mock.AsyncMock()) as fetch:
      self.manager.download(self._big_bundle(), self.dest, "chestnut")
    fetch.assert_called_once()

  def _slot_stored(self, chestnut_present: bool, queued=None):
    self.manager.chestnut_present = chestnut_present
    raw = self._big_bundle().to_dict()
    self.manager.params.get.side_effect = lambda key, *a, **k: {ACTIVE_BUNDLE_KEYS["chestnut"]: raw,
                                                                 "ModelManager_DownloadRef": queued}.get(key)

  def test_a_chestnut_fitted_later_fetches_the_files_once(self):
    self._slot_stored(chestnut_present=True)
    with mock.patch.object(manager_module, '_bundle_is_valid_locally', return_value=False):
      self.manager._fetch_big_model_files()
      self.manager._fetch_big_model_files()
    queued = [c for c in self.manager.params.put.call_args_list if c.args[0] == "ModelManager_DownloadRef"]
    assert [c.args[1] for c in queued] == ["big"], "once per ref, so a failing download cannot spin"

  def test_files_present_queue_nothing(self):
    self._slot_stored(chestnut_present=True)
    with mock.patch.object(manager_module, '_bundle_is_valid_locally', return_value=True):
      self.manager._fetch_big_model_files()
    self.manager.params.put.assert_not_called()

  def test_no_chestnut_queues_nothing(self):
    self._slot_stored(chestnut_present=False)
    with mock.patch.object(manager_module, '_bundle_is_valid_locally', return_value=False) as check:
      self.manager._fetch_big_model_files()
    check.assert_not_called()
    self.manager.params.put.assert_not_called()

  def test_a_big_pick_without_a_chestnut_queues_nothing(self):
    # zoompilot's default small model is left out, and with no chestnut the main loop fetches no files
    self._slot_stored(chestnut_present=False)
    self.manager.sm = mock.MagicMock()
    self.manager.sm.__getitem__.return_value.chestnutPresent = False
    self.manager.params.get_bool.return_value = False   # no ChestnutSeen either
    self.manager.model_fetcher = mock.MagicMock()
    self.manager.model_fetcher.get_bundles_for_source.return_value = []
    with mock.patch.object(manager_module, 'Ratekeeper') as rk, \
         mock.patch.object(manager_module, 'validate_active_bundles'):
      rk.return_value.keep_time.side_effect = [None, None, StopIteration]   # two ticks, then out of the loop
      with self.assertRaises(StopIteration):
        self.manager.main_thread()
    queued = [c for c in self.manager.params.put.call_args_list if c.args[0] == "ModelManager_DownloadRef"]
    assert queued == []

  def test_a_chestnut_seen_on_an_earlier_drive_fetches_without_it(self):
    # a board powered with the ignition is absent offroad, when the manager runs
    self._slot_stored(chestnut_present=False)
    self.manager.chestnut_seen = True
    with mock.patch.object(manager_module, '_bundle_is_valid_locally', return_value=False):
      self.manager._fetch_big_model_files()
    queued = [c for c in self.manager.params.put.call_args_list if c.args[0] == "ModelManager_DownloadRef"]
    assert [c.args[1] for c in queued] == ["big"]

  def test_offline_spends_nothing_and_fetches_once_online(self):
    self._slot_stored(chestnut_present=True)
    self.manager.online = False
    with mock.patch.object(manager_module, '_bundle_is_valid_locally', return_value=False):
      self.manager._fetch_big_model_files()
      self.manager.params.put.assert_not_called()
      self.manager.online = True
      self.manager._fetch_big_model_files()
    queued = [c for c in self.manager.params.put.call_args_list if c.args[0] == "ModelManager_DownloadRef"]
    assert [c.args[1] for c in queued] == ["big"]

  def test_a_download_in_flight_is_not_interrupted(self):
    self._slot_stored(chestnut_present=True, queued="other")
    with mock.patch.object(manager_module, '_bundle_is_valid_locally', return_value=False):
      self.manager._fetch_big_model_files()
    self.manager.params.put.assert_not_called()

  def test_a_pick_downloads_at_once_on_a_chestnut_seen_before(self):
    self.manager.chestnut_seen = True
    with mock.patch.object(self.manager, '_process_artifact', new=mock.AsyncMock()) as fetch:
      self.manager.download(self._big_bundle(), self.dest, "chestnut")
    fetch.assert_called_once()

  def test_a_chestnut_download_shows_while_it_runs(self):
    self.manager.chestnut_present = True
    self.manager._chestnut_alerts["Offroad_ChestnutModelMissing"] = True
    with mock.patch.object(self.manager, '_process_artifact', new=mock.AsyncMock()):
      self.manager.download(self._big_bundle(), self.dest, "chestnut")
    assert self.alerts.call_args_list == [mock.call("Offroad_ChestnutModelMissing", False),
                                          mock.call("Offroad_ChestnutModelDownloading", True),
                                          mock.call("Offroad_ChestnutModelDownloading", False)]


class TestDefaultBigModel(ManagerDownloadTestBase):
  # an empty big slot runs comma's bundled big model, pulled from LFS if it is a pointer

  def setUp(self):
    super().setUp()
    self.store: dict = {}
    self.manager.params.get.side_effect = lambda key, *a, **k: self.store.get(key)
    self.manager.params.put.side_effect = lambda key, value, *a, **k: self.store.__setitem__(key, value)
    self.manager._bundled_pull_started = False
    self.manager._chestnut_alerts = dict.fromkeys(manager_module.CHESTNUT_ALERTS)
    self.calls: list = []
    self.enterContext(mock.patch.object(manager_module.ModelManagerSP, '_fetch_bundled_big_model', side_effect=lambda: self.calls.append('fetch')))
    self.enterContext(mock.patch.object(manager_module.threading, 'Thread', side_effect=lambda target, daemon: mock.Mock(start=target)))
    self.pointer = self.enterContext(mock.patch.object(manager_module, 'is_lfs_pointer', return_value=True))
    self.reset()

  def reset(self):
    self.store.clear()
    self.calls.clear()
    self.manager.params.put.reset_mock()
    self.manager._big_files_checked = set()
    self.manager._bundled_pull_started = False
    self.manager.chestnut_present, self.manager.chestnut_seen, self.manager.online = True, False, True

  def queued(self) -> list:
    return [c.args[1] for c in self.manager.params.put.call_args_list if c.args[0] == "ModelManager_DownloadRef"]

  def test_an_empty_slot_pulls_the_bundled_model_once_and_queues_nothing(self):
    self.manager._fetch_big_model_files()
    self.manager._fetch_big_model_files()
    assert self.calls == ['fetch']
    assert self.queued() == []

  def test_a_chestnut_seen_before_pulls_it_too(self):
    self.manager.chestnut_present, self.manager.chestnut_seen = False, True
    self.manager._fetch_big_model_files()
    assert len(self.calls) == 1

  def test_a_real_bundled_model_is_not_pulled(self):
    self.pointer.return_value = False
    self.manager._fetch_big_model_files()
    assert self.calls == []

  def test_nothing_is_pulled_when_it_should_not_be(self):
    for change in (lambda: setattr(self.manager, 'chestnut_present', False),   # never had a chestnut: Jetlink only
                   lambda: setattr(self.manager, 'online', False),
                   lambda: self.store.__setitem__("ModelManager_DownloadRef", "other")):
      self.reset()
      change()
      self.manager._fetch_big_model_files()
      assert self.calls == []

  def test_a_saved_pick_is_left_alone(self):
    self.store[ACTIVE_BUNDLE_KEYS["chestnut"]] = {"ref": DEFAULT_BIG_MODEL_REF}
    with mock.patch.object(manager_module, 'get_selected_bundle', return_value=None):
      self.manager._fetch_big_model_files()
    assert self.calls == []
    assert self.store[ACTIVE_BUNDLE_KEYS["chestnut"]] == {"ref": DEFAULT_BIG_MODEL_REF}

  def test_the_missing_alert_follows_what_the_chestnut_can_run(self):
    for owner, pick, runnable, compiled, shown in ((True, None, None, False, True), (True, None, None, True, False),
                                                   (True, {"ref": "picked"}, None, False, True),
                                                   (True, {"ref": "picked"}, object(), False, False), (False, None, None, False, False)):
      self.store.clear()
      if pick is not None:
        self.store[ACTIVE_BUNDLE_KEYS["chestnut"]] = pick
      self.manager.chestnut_present = owner
      with mock.patch.object(manager_module, 'get_active_bundle', return_value=runnable), \
           mock.patch.object(manager_module, 'chestnut_compiled', return_value=compiled):
        self.manager._update_missing_alert()
      assert self.manager._chestnut_alerts["Offroad_ChestnutModelMissing"] is shown

class TestBundledFetch(ManagerDownloadTestBase):
  # the bundled big model comes straight from the LFS bucket, verified against its pointer

  def setUp(self):
    super().setUp()
    self.dir = Path(tempfile.mkdtemp())
    self.addCleanup(shutil.rmtree, self.dir)
    self.data = WHOLE_BODY
    self.oid = sha256(self.data)
    self.model = self.dir / 'big_driving_tinygrad.pkl'
    self.pointer = self.make_pointer(self.oid)
    self.model.write_bytes(self.pointer)
    self.enterContext(mock.patch.object(manager_module, 'modeld_pkl_path', return_value=self.model))
    self.enterContext(mock.patch.object(manager_module, 'LFS_BUCKET_URL', self.base_url + '/'))
    self.manager.params.get.side_effect = lambda key, *a, **k: None  # no download ref, as when the bundled pull runs
    self.manager._chestnut_alerts = dict.fromkeys(manager_module.CHESTNUT_ALERTS)
    self.get = self.enterContext(mock.patch.object(manager_module.requests, 'get', wraps=requests.get))

  def make_pointer(self, oid: str) -> bytes:
    return f'version https://git-lfs.github.com/spec/v1\noid sha256:{oid}\nsize {len(self.data)}\n'.encode()

  def leftovers(self):
    return sorted(p.name for p in self.dir.iterdir())

  def test_a_good_download_replaces_the_pointer(self):
    self.manager._fetch_bundled_big_model()
    assert self.model.read_bytes() == self.data
    assert self.get.call_args.args[0].endswith(self.oid)
    assert self.leftovers() == ['big_driving_tinygrad.pkl']
    assert self.manager._chestnut_alerts["Offroad_ChestnutModelDownloading"] is False

  def test_the_download_is_in_pieces_with_retries(self):
    self.server.fail_times = {piece_range(2): 1}
    self.manager._fetch_bundled_big_model()
    assert self.model.read_bytes() == self.data
    assert self.piece_requests().count(piece_range(2)) == 2

  def test_a_download_of_another_sha_keeps_the_pointer(self):
    self.pointer = self.make_pointer(sha256(b'something else'))
    self.model.write_bytes(self.pointer)
    self.manager._fetch_bundled_big_model()
    assert self.model.read_bytes() == self.pointer
    assert self.leftovers() == ['big_driving_tinygrad.pkl']

  def test_a_same_size_download_with_another_sha_keeps_the_pointer(self):
    self.server.corrupt = True
    self.manager._fetch_bundled_big_model()
    assert self.model.read_bytes() == self.pointer
    assert self.leftovers() == ['big_driving_tinygrad.pkl']

  def test_a_failed_pull_keeps_the_pointer_and_clears_downloading(self):
    self.manager._chestnut_alerts["Offroad_ChestnutModelDownloading"] = True
    self.get.side_effect = requests.ConnectionError("offline")
    self.manager._fetch_bundled_big_model()
    self.manager.chestnut_present, self.manager.online = True, True
    self.manager.params.get.side_effect = lambda key, *a, **k: None
    with mock.patch.object(manager_module, 'chestnut_compiled', return_value=False), \
         mock.patch.object(manager_module, 'get_active_bundle', return_value=None):
      self.manager._update_missing_alert()
    assert self.model.read_bytes() == self.pointer
    assert self.manager._chestnut_alerts["Offroad_ChestnutModelDownloading"] is False
    assert self.manager._chestnut_alerts["Offroad_ChestnutModelMissing"] is True

  def pull(self):
    self.manager._bundled_pull_started = False
    inline = mock.Mock(wraps=threading, Thread=lambda target, daemon: mock.Mock(start=target))  # the thread runs inline
    with mock.patch.object(manager_module, 'threading', inline):
      self.manager._pull_bundled_big_model()

  def test_a_pull_shows_downloading_until_the_fetch_ends(self):
    seen = []
    def downloading():
      seen.append(self.manager._chestnut_alerts["Offroad_ChestnutModelDownloading"])
    with mock.patch.object(manager_module.ModelManagerSP, '_fetch_bundled_big_model', side_effect=downloading):
      self.pull()
    assert seen == [True]
    self.manager._fetch_bundled_big_model()
    assert self.manager._chestnut_alerts["Offroad_ChestnutModelDownloading"] is False

  def test_a_stale_part_file_is_removed_before_a_pull(self):
    part = self.dir / '.big_driving_tinygrad.pkl.part'
    part.write_bytes(b'x' * 50_000)  # left by a manager killed mid-download
    with mock.patch.object(manager_module.ModelManagerSP, '_fetch_bundled_big_model'):
      self.pull()
    assert self.leftovers() == ['big_driving_tinygrad.pkl']
    assert self.model.read_bytes() == self.pointer

  def test_a_stale_part_file_is_removed_when_the_model_is_real(self):
    self.model.write_bytes(self.data)
    (self.dir / '.big_driving_tinygrad.pkl.part').write_bytes(b'x' * 50)
    self.pull()
    assert self.leftovers() == ['big_driving_tinygrad.pkl']
    assert self.model.read_bytes() == self.data
    assert self.get.call_count == 0

  def test_a_stale_part_file_does_not_leak_into_the_download(self):
    (self.dir / '.big_driving_tinygrad.pkl.part').write_bytes(b'x' * 50_000)
    self.pull()
    assert self.model.read_bytes() == self.data
    assert self.leftovers() == ['big_driving_tinygrad.pkl']

  def test_the_download_thread_is_a_daemon(self):
    self.manager._bundled_pull_started = False
    with mock.patch.object(manager_module.threading, 'Thread') as thread:
      self.manager._pull_bundled_big_model()
    assert thread.call_args.kwargs == {'target': self.manager._fetch_bundled_big_model, 'daemon': True}
    thread.return_value.start.assert_called_once()

  def test_a_stale_part_file_is_removed_at_manager_start(self):
    part = self.dir / '.big_driving_tinygrad.pkl.part'
    part.write_bytes(b'x' * 50_000)
    mocks = [mock.patch.object(manager_module, n) for n in ('Params', 'ModelFetcherZP', 'get_active_bundle', 'set_offroad_alert')]
    mocks += [mock.patch.object(manager_module.messaging, n) for n in ('PubMaster', 'SubMaster')]
    for m in mocks:
      self.enterContext(m)
    ModelManagerSP()
    assert self.leftovers() == ['big_driving_tinygrad.pkl']
    assert self.model.read_bytes() == self.pointer

  def test_progress_moves_from_downloading_through_verifying_to_cached(self):
    ds = custom.ModelManagerSP.DownloadStatus
    seen = []
    def record(*args):
      bundle = self.manager.selected_bundle
      if bundle is not None:
        p = bundle.models[0].artifact.downloadProgress
        seen.append((bundle.internalName, p.status, p.progress, p.eta, p.speed))
    self.pm.send.side_effect = record
    self.manager._fetch_bundled_big_model()
    statuses = [x[1] for x in seen]
    assert statuses[0] == ds.downloading
    assert ds.verifying in statuses
    assert statuses[-1] == ds.cached
    assert statuses.index(ds.verifying) > 0
    assert all(s in (ds.downloading, ds.verifying, ds.cached) for s in statuses)
    assert seen[-1][2] == 100
    assert {x[0] for x in seen} == {'Springbock (default)'}
    downloading = [x for x in seen if x[1] == ds.downloading]
    assert all(x[2] <= 99 for x in downloading)
    assert self.model.read_bytes() == self.data
    assert self.manager.selected_bundle is None  # cleared, the picker shows the model label

  def user_pick(self):
    pick = custom.ModelManagerSP.ModelBundle.new_message()
    pick.internalName = 'User Pick'
    pick.init('models', 1)
    pick.status = custom.ModelManagerSP.DownloadStatus.downloading
    return pick

  def test_a_user_pick_started_mid_pull_is_left_alone(self):
    ds = custom.ModelManagerSP.DownloadStatus
    pick = self.user_pick()
    real = manager_module._verify_file
    def verify_then_pick(path, oid):
      self.manager.selected_bundle = pick  # the user starts a download while the pull verifies
      return real(path, oid)
    with mock.patch.object(manager_module, '_verify_file', side_effect=verify_then_pick):
      self.manager._fetch_bundled_big_model()
    assert self.model.read_bytes() == self.data
    assert self.manager.selected_bundle is pick
    assert pick.status == ds.downloading
    assert pick.models[0].artifact.downloadProgress.status != ds.cached

  def test_a_user_pick_started_mid_pull_is_left_alone_on_failure(self):
    ds = custom.ModelManagerSP.DownloadStatus
    pick = self.user_pick()
    self.server.corrupt = True
    real = manager_module._verify_file
    def verify_then_pick(path, oid):
      self.manager.selected_bundle = pick
      return real(path, oid)
    with mock.patch.object(manager_module, '_verify_file', side_effect=verify_then_pick):
      self.manager._fetch_bundled_big_model()
    assert self.model.read_bytes() == self.pointer
    assert self.manager.selected_bundle is pick
    assert pick.status == ds.downloading

  def test_the_picker_is_released_after_a_good_pull(self):
    ds = custom.ModelManagerSP.DownloadStatus
    published = []
    def record(*args):
      b = self.manager.selected_bundle
      published.append(None if b is None else (b.internalName, b.status))
    self.pm.send.side_effect = record
    self.manager._fetch_bundled_big_model()
    assert ('Springbock (default)', ds.cached) in published
    assert published[-1] is None
    assert self.manager.selected_bundle is None
    assert self.model.read_bytes() == self.data

  def test_the_picker_is_released_after_a_failed_pull(self):
    ds = custom.ModelManagerSP.DownloadStatus
    published = []
    def record(*args):
      b = self.manager.selected_bundle
      published.append(None if b is None else (b.internalName, b.status))
    self.pm.send.side_effect = record
    self.server.corrupt = True
    self.manager._fetch_bundled_big_model()
    assert ('Springbock (default)', ds.failed) in published
    assert published[-1] is None
    assert self.manager.selected_bundle is None
    assert self.model.read_bytes() == self.pointer

  def test_a_bad_download_is_never_published_as_cached(self):
    ds = custom.ModelManagerSP.DownloadStatus
    published = []
    def record(*args):
      b = self.manager.selected_bundle
      if b is not None:
        published.append(b.models[0].artifact.downloadProgress.status)
    self.pm.send.side_effect = record
    self.server.corrupt = True
    self.manager._fetch_bundled_big_model()
    assert ds.failed in published
    assert ds.cached not in published

  def test_a_hung_read_does_not_hold_the_deadline(self):
    self.server.hang = threading.Event()
    self.addCleanup(self.server.hang.set)
    self.enterContext(mock.patch.object(manager_module, 'BUNDLED_PULL_TIMEOUT', 0.5))
    start = time.monotonic()
    self.manager._fetch_bundled_big_model()
    assert time.monotonic() - start < 3
    assert self.model.read_bytes() == self.pointer
    assert self.leftovers() == ['big_driving_tinygrad.pkl']
    assert self.manager.selected_bundle is None
    assert self.manager._chestnut_alerts["Offroad_ChestnutModelDownloading"] is False

  def published_progress(self):
    seen = []
    def record(*args):
      b = self.manager.selected_bundle
      if b is not None and b.internalName.endswith(' (default)'):
        p = b.models[0].artifact.downloadProgress
        seen.append((p.status, p.progress, self.model.read_bytes() == self.data))
    self.pm.send.side_effect = record
    return seen

  def test_cached_is_published_only_after_the_rename(self):
    ds = custom.ModelManagerSP.DownloadStatus
    seen = self.published_progress()
    self.manager._fetch_bundled_big_model()
    cached = [x for x in seen if x[0] == ds.cached]
    assert cached and all(renamed for _, _, renamed in cached)

  def test_the_pull_publishes_verifying(self):
    ds = custom.ModelManagerSP.DownloadStatus
    seen = self.published_progress()
    self.manager._fetch_bundled_big_model()
    assert (ds.verifying, 99) in [(s, p) for s, p, _ in seen]

  def test_the_pull_publishes_downloading_at_zero_first(self):
    ds = custom.ModelManagerSP.DownloadStatus
    seen = self.published_progress()
    self.manager._fetch_bundled_big_model()
    assert seen[0][:2] == (ds.downloading, 0)

  def test_the_temp_file_is_beside_the_model(self):
    with mock.patch.object(manager_module, '_prepare_target', wraps=manager_module._prepare_target) as prepare:
      self.manager._fetch_bundled_big_model()
    part = Path(prepare.call_args.args[0])
    assert part.parent == self.model.parent
    assert part.name == '.big_driving_tinygrad.pkl.part'

  def test_a_pointer_with_a_bad_oid_is_not_fetched(self):
    for oid in ('../../etc/passwd', 'A' * 64, 'a' * 63):
      bad = self.make_pointer(oid)
      self.model.write_bytes(bad)
      self.manager._fetch_bundled_big_model()
      assert self.model.read_bytes() == bad
    assert self.get.call_count == 0

  def test_the_model_keeps_its_mode(self):
    os.chmod(self.model, 0o755)
    self.manager._fetch_bundled_big_model()
    assert self.model.read_bytes() == self.data
    assert self.model.stat().st_mode & 0o777 == 0o755

  def test_a_full_disk_keeps_the_pointer_and_clears_the_temp_file(self):
    full = OSError(errno.ENOSPC, 'No space left on device')
    with mock.patch.object(manager_module, '_fetch_piece', side_effect=full):
      self.manager._fetch_bundled_big_model()
    assert self.model.read_bytes() == self.pointer
    assert self.leftovers() == ['big_driving_tinygrad.pkl']
    assert self.manager._chestnut_alerts["Offroad_ChestnutModelDownloading"] is False

  def test_a_slow_server_hits_the_deadline_and_cancels_the_pieces(self):
    self.server.drip = 0.05  # a full piece would take 50 s
    self.addCleanup(self.server.stop.set)
    cancels = []
    real = manager_module._fetch_piece
    self.enterContext(mock.patch.object(manager_module, '_fetch_piece', side_effect=lambda *a: (cancels.append(a[6]), real(*a))[1]))
    self.enterContext(mock.patch.object(manager_module, 'BUNDLED_PULL_TIMEOUT', 0.5))
    start = time.monotonic()
    self.manager._fetch_bundled_big_model()
    assert time.monotonic() - start < 5
    assert cancels
    assert all(c.is_set() for c in cancels)
    assert self.model.read_bytes() == self.pointer
    assert self.leftovers() == ['big_driving_tinygrad.pkl']
    assert self.manager._chestnut_alerts["Offroad_ChestnutModelDownloading"] is False

  def test_the_fetch_leaves_git_alone(self):
    # launch skips a staged update when anything in .git is newer than .overlay_init
    git_dir = Path(subprocess.run(['git', 'rev-parse', '--absolute-git-dir'], cwd=BASEDIR, capture_output=True, text=True, check=True).stdout.strip())
    paths = [git_dir, *git_dir.rglob('*')]
    before = {p: p.stat().st_mtime_ns for p in paths if p.exists()}
    overlay_ns = max(before.values()) + 10**9
    self.manager._fetch_bundled_big_model()
    assert self.model.read_bytes() == self.data
    after = {p: p.stat().st_mtime_ns for p in [git_dir, *git_dir.rglob('*')] if p.exists()}
    newer = [str(p) for p, t in after.items() if t > overlay_ns or before.get(p) != t]
    assert newer == []


@unittest.skipUnless(os.environ.get('RUN_INTEGRATION_TESTS'), 'requires external network')
class TestLiveModelManifest(OpenpilotTestCase):
  def test_all_manifest_urls_available(self):
    from openpilot.sunnypilot.models.fetcher import ModelFetcher

    manifest = requests.get(ModelFetcher.MODEL_URL_CHESTNUT, timeout=30).json()
    session = requests.Session()
    dead = []

    for bundle in manifest.get('bundles', []):
      for model in bundle.get('models', []):
        artifact = model['artifact']
        url = artifact['download_uri']['url']
        try:
          r = session.head(url, timeout=15, allow_redirects=True)
          if r.status_code != 200:
            dead.append(f"{bundle.get('short_name')}: HTTP {r.status_code} {url}")
        except requests.RequestException as e:
          dead.append(f"{bundle.get('short_name')}: {type(e).__name__} {url}")
    assert not dead, "unreachable model URLs:\n" + "\n".join(dead)


if __name__ == '__main__':
  unittest.main()
