#!/usr/bin/env python3
import time

import numpy as np

import openpilot.cereal.messaging as messaging
from msgq.visionipc import VisionIpcServer
from openpilot.cereal.visionipc import VisionStreamType
from openpilot.common.realtime import Ratekeeper
from openpilot.common.swaglog import cloudlog
from openpilot.selfdrive.navigation.helpers import latest_gps_source
from openpilot.selfdrive.navigation.pmtiles import PMTiles
from openpilot.selfdrive.navigation.renderer import SIZE, MapRenderer, mercator
from openpilot.selfdrive.navigation.route import RouteTracker
from openpilot.selfdrive.navigation.tiles import RemoteTiles

RETRY_SECONDS = 10


class MapsD:
  def __init__(self):
    self.renderer = None
    self.tracker = None
    self.route = np.empty((0, 2))
    self.route_mercator = np.empty((0, 2))
    self.prefetched = False
    self.retry_at = 0.0
    self._last_gps: tuple[str, int] | None = None
    self._last_pose: tuple[float, float, float] | None = None
    self._last_frame: tuple[np.ndarray, bool] | None = None
    self._black = np.zeros((SIZE, SIZE), dtype=np.uint8)

  def _clear_cache(self):
    self._last_gps = None
    self._last_pose = None
    self._last_frame = None

  def update(self, sm) -> tuple[np.ndarray, int]:
    """The map frame for the latest messages: black with a zero timestamp without a usable map, never stale."""
    if sm.updated['navRoute']:
      route = np.array([(c.longitude, c.latitude) for c in sm['navRoute'].coordinates], dtype=np.float64).reshape((-1, 2))
      if not np.array_equal(route, self.route):
        self.route = route
        self.route_mercator = mercator(route) if len(route) >= 2 else np.empty((0, 2))
        self.tracker = RouteTracker(route) if len(route) >= 2 else None  # progress along the route starts over
        self.prefetched = False
        self._clear_cache()
    now = time.monotonic()
    source = latest_gps_source(sm)
    try:
      if self.tracker is not None and now >= self.retry_at:
        if self.renderer is None:
          self.renderer = MapRenderer(PMTiles(RemoteTiles()))
        if not self.prefetched:
          # TODO: fetch the tiles more intelligently on demand
          # Every tile the route can show is fetched up front, so each render below is a cache hit.
          self.renderer.prefetch(self.route)
          self.prefetched = True
        if source is not None:
          timestamp = sm.logMonoTime[source]
          gps_key = (source, timestamp)
          if gps_key != self._last_gps or self._last_frame is None:
            gps = sm[source]
            # As in training, the map is centered on the route and headed along it, not at the GPS fix.
            pose = self.tracker.snap(gps.longitude, gps.latitude)
            if pose != self._last_pose or self._last_frame is None:
              self._last_frame = self.renderer.render(*pose, self.route, route_mercator=self.route_mercator)
              self._last_pose = pose
            self._last_gps = gps_key
          image, valid = self._last_frame
          if valid:
            return image, timestamp
        else:
          self._clear_cache()
    except Exception:  # a failed fetch, or a corrupt cached tile
      cloudlog.exception('mapsd.render_failed')
      self.close()  # a changed archive needs a fresh reader
      self.retry_at = now + RETRY_SECONDS
    return self._black, 0

  def close(self):
    if self.renderer is not None:
      self.renderer.archive.close()
    self.renderer = None
    self.prefetched = False
    self._clear_cache()


def main():
  rk = Ratekeeper(20.0)
  sm = messaging.SubMaster(['gpsLocation', 'gpsLocationExternal', 'navRoute'])
  server = VisionIpcServer('mapsd')
  server.create_buffers_with_sizes(VisionStreamType.VISION_STREAM_MAP, 4, SIZE, SIZE, SIZE * SIZE, SIZE, SIZE * SIZE)
  server.start_listener()
  mapsd = MapsD()
  last_image = None
  frame_bytes = b''
  try:
    while True:
      sm.update(0)
      image, timestamp = mapsd.update(sm)
      if image is not last_image:
        last_image = image
        frame_bytes = image.tobytes()
      server.send(VisionStreamType.VISION_STREAM_MAP, frame_bytes, rk.frame, timestamp, time.monotonic_ns())
      rk.keep_time()
  finally:
    mapsd.close()


if __name__ == '__main__':
  main()
