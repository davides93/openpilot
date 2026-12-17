#!/usr/bin/env python3
import threading
import time

import numpy as np

import openpilot.cereal.messaging as messaging
from msgq.visionipc import VisionIpcServer
from openpilot.cereal.visionipc import VisionStreamType
from openpilot.common.realtime import Ratekeeper
from openpilot.common.swaglog import cloudlog
from openpilot.selfdrive.navigation.helpers import latest_gps_source
from openpilot.selfdrive.navigation.pmtiles import PMTiles
from openpilot.selfdrive.navigation.renderer import LOOKAHEAD_DISTANCE, PREFETCH_STRIDE, SIZE, ZOOM, MapRenderer, route_tiles, view_tiles
from openpilot.selfdrive.navigation.route import RouteTracker
from openpilot.selfdrive.navigation.tiles import RemoteTiles

RETRY_SECONDS = 10


class _PrefetchWorker:
  """Background worker that initializes RemoteTiles/PMTiles and prefetches viewport and lookahead tiles."""

  def __init__(self):
    self._cond = threading.Condition()
    self._generation = 0
    self._route: np.ndarray | None = None
    self._viewport_pos: tuple[float, float] | None = None
    self._lookahead_start = 0.0
    self._need_viewport = False
    self._need_lookahead = False
    self._reset_requested = False
    self._stop_requested = False
    self._archive: PMTiles | None = None
    self._error = False
    self._thread = threading.Thread(target=self._run, name='mapsd-prefetch', daemon=True)
    self._thread.start()

  @property
  def archive(self) -> PMTiles | None:
    with self._cond:
      return self._archive

  def take_error(self) -> bool:
    with self._cond:
      err = self._error
      self._error = False
      return err

  def set_route(self, route: np.ndarray, viewport_pos: tuple[float, float] | None, lookahead_start: float):
    with self._cond:
      self._generation += 1
      self._route = route.copy()
      self._viewport_pos = viewport_pos
      self._lookahead_start = lookahead_start
      self._need_viewport = viewport_pos is not None
      self._need_lookahead = True
      self._cond.notify()

  def cancel(self):
    with self._cond:
      self._generation += 1
      self._route = None
      self._viewport_pos = None
      self._need_viewport = False
      self._need_lookahead = False
      self._cond.notify()

  def request_viewport(self, viewport_pos: tuple[float, float], *, preempt: bool = False):
    with self._cond:
      if self._route is None:
        return
      if preempt:
        self._generation += 1
      self._viewport_pos = viewport_pos
      self._need_viewport = True
      self._cond.notify()

  def request_lookahead(self, lookahead_start: float):
    with self._cond:
      if self._route is None:
        return
      self._lookahead_start = lookahead_start
      self._need_lookahead = True
      self._cond.notify()

  def reset(self):
    with self._cond:
      self._generation += 1
      self._route = None
      self._viewport_pos = None
      self._need_viewport = False
      self._need_lookahead = False
      self._reset_requested = True
      self._error = False
      self._cond.notify()

  def stop(self):
    with self._cond:
      self._generation += 1
      self._stop_requested = True
      self._cond.notify()
    self._thread.join()

  def _is_canceled(self, generation: int) -> bool:
    with self._cond:
      return self._stop_requested or self._reset_requested or self._generation != generation

  def _close_archive(self, archive: PMTiles | None):
    if archive is not None:
      archive.close()

  def _run(self):
    archive: PMTiles | None = None
    while True:
      with self._cond:
        while not (self._stop_requested or self._reset_requested or
                   (self._route is not None and (archive is None or self._need_viewport or self._need_lookahead))):
          self._cond.wait()

        if self._stop_requested:
          self._archive = None
          break

        if self._reset_requested:
          self._reset_requested = False
          self._archive = None
          to_close, archive = archive, None
          did_reset = True
        else:
          did_reset = False
          to_close = None
          gen = self._generation
          route = self._route
          viewport_pos = self._viewport_pos
          lookahead_start = self._lookahead_start
          do_viewport = self._need_viewport
          do_lookahead = self._need_lookahead and not do_viewport
          if do_viewport:
            self._need_viewport = False
          elif do_lookahead:
            self._need_lookahead = False

      if did_reset:
        self._close_archive(to_close)
        continue

      canceled = lambda g=gen: self._is_canceled(g)  # noqa: E731
      try:
        if archive is None:
          new_archive = PMTiles(RemoteTiles())
          with self._cond:
            if self._stop_requested or self._reset_requested:
              discard = new_archive
            else:
              archive = new_archive
              self._archive = archive
              discard = None
          if discard is not None:
            self._close_archive(discard)
            continue

        zoom = min(max(ZOOM, archive.min_zoom), archive.max_zoom)
        if do_viewport and viewport_pos is not None:
          tiles = [(zoom, x, y) for x, y in view_tiles(*viewport_pos, zoom)]
          archive.prefetch(tiles, canceled=canceled)
        elif do_lookahead and route is not None:
          tiles = [(zoom, x, y) for x, y in route_tiles(route, zoom, start=lookahead_start, length=LOOKAHEAD_DISTANCE)]
          archive.prefetch(tiles, canceled=canceled)
      except Exception:
        cloudlog.exception('mapsd.prefetch_failed')
        with self._cond:
          self._archive = None
          self._route = None
          self._viewport_pos = None
          self._error = True
          self._need_viewport = False
          self._need_lookahead = False
        self._close_archive(archive)
        archive = None

    self._close_archive(archive)


class MapsD:
  def __init__(self):
    self.renderer: MapRenderer | None = None
    self.tracker: RouteTracker | None = None
    self.route = np.empty((0, 2))
    self.retry_at = 0.0
    self._worker: _PrefetchWorker | None = None
    self._route_dispatched = False
    self._viewport_dispatched = False
    self._prefetched_progress = -np.inf
    self._requested_viewport_tiles: tuple[tuple[int, int], ...] | None = None

  def _reset_reader(self):
    self.renderer = None
    self._route_dispatched = False
    self._viewport_dispatched = False
    self._prefetched_progress = -np.inf
    self._requested_viewport_tiles = None
    if self._worker is not None:
      self._worker.reset()

  def update(self, sm) -> tuple[np.ndarray, int]:
    """The map frame for the latest messages: black with a zero timestamp without a usable map, never stale."""
    if sm.updated['navRoute']:
      route = np.array([(c.longitude, c.latitude) for c in sm['navRoute'].coordinates], dtype=np.float64).reshape((-1, 2))
      if not np.array_equal(route, self.route):
        self.route = route
        self.tracker = RouteTracker(route) if len(route) >= 2 else None  # progress along the route starts over
        self._route_dispatched = False
        self._viewport_dispatched = False
        self._prefetched_progress = -np.inf
        self._requested_viewport_tiles = None
        if self._worker is not None:
          self._worker.cancel()

    now = time.monotonic()
    if self._worker is not None and self._worker.take_error():
      self._reset_reader()
      self.retry_at = now + RETRY_SECONDS

    source = latest_gps_source(sm)
    try:
      if self.tracker is not None and now >= self.retry_at:
        if source is not None:
          gps = sm[source]
          # As in training, the map is centered on the route and headed along it, not at the GPS fix.
          pose = self.tracker.snap(gps.longitude, gps.latitude)
          progress = self.tracker.progress
        else:
          pose = None
          progress = self.tracker.progress if np.isfinite(self.tracker.progress) else 0.0

        if self._worker is None:
          self._worker = _PrefetchWorker()

        if not self._route_dispatched:
          viewport_pos = (pose[0], pose[1]) if pose is not None else None
          self._worker.set_route(self.route, viewport_pos, progress)
          self._route_dispatched = True
          self._viewport_dispatched = viewport_pos is not None
          self._prefetched_progress = progress
          if pose is not None and self.renderer is not None:
            self._requested_viewport_tiles = tuple(self.renderer.view_tiles(pose[0], pose[1]))
        elif pose is not None:
          if not self._viewport_dispatched:
            self._worker.request_viewport((pose[0], pose[1]), preempt=True)
            self._viewport_dispatched = True
          if progress >= self._prefetched_progress + PREFETCH_STRIDE or progress < self._prefetched_progress:
            self._worker.request_lookahead(progress)
            self._prefetched_progress = progress

        archive = self._worker.archive
        if archive is not None:
          if self.renderer is None or self.renderer.archive is not archive:
            self.renderer = MapRenderer(archive, cache_only=True)
            self._requested_viewport_tiles = None
          if pose is not None and source is not None:
            image, valid = self.renderer.render(*pose, self.route)
            if valid:
              return image, sm.logMonoTime[source]
            current_tiles = tuple(self.renderer.view_tiles(pose[0], pose[1]))
            if current_tiles != self._requested_viewport_tiles:
              self._requested_viewport_tiles = current_tiles
              self._worker.request_viewport((pose[0], pose[1]), preempt=True)
    except Exception:  # a corrupt cached tile or unexpected render error
      cloudlog.exception('mapsd.render_failed')
      self._reset_reader()  # a changed archive needs a fresh reader
      self.retry_at = now + RETRY_SECONDS
    return np.zeros((SIZE, SIZE), dtype=np.uint8), 0

  def close(self):
    if self._worker is not None:
      self._worker.stop()
      self._worker = None
    self.renderer = None
    self._route_dispatched = False
    self._viewport_dispatched = False
    self._prefetched_progress = -np.inf
    self._requested_viewport_tiles = None


def main():
  rk = Ratekeeper(20.0)
  sm = messaging.SubMaster(['gpsLocation', 'gpsLocationExternal', 'navRoute'])
  server = VisionIpcServer('mapsd')
  server.create_buffers_with_sizes(VisionStreamType.VISION_STREAM_MAP, 4, SIZE, SIZE, SIZE * SIZE, SIZE, SIZE * SIZE)
  server.start_listener()
  mapsd = MapsD()
  try:
    while True:
      sm.update(0)
      image, timestamp = mapsd.update(sm)
      server.send(VisionStreamType.VISION_STREAM_MAP, image.tobytes(), rk.frame, timestamp, time.monotonic_ns())
      rk.keep_time()
  finally:
    mapsd.close()


if __name__ == '__main__':
  main()
