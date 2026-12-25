#!/usr/bin/env python3
from dataclasses import dataclass
import os
import threading
import time
from typing import Any

import numpy as np
import requests

import openpilot.cereal.messaging as messaging
from openpilot.cereal import log
from openpilot.common.api import API_HOST, Api
from openpilot.common.constants import CV
from openpilot.common.params import Params
from openpilot.common.realtime import Ratekeeper
from openpilot.common.swaglog import cloudlog
from openpilot.selfdrive.navigation.helpers import latest_gps_source
from openpilot.selfdrive.navigation.route import along_path, along_path_with_segment, local_meters

SpeedLimitSign = log.NavInstruction.SpeedLimitSign

REROUTE_DISTANCE = 25
MANEUVER_TRANSITION_THRESHOLD = 10
REROUTE_COUNTER_MIN = 3
ROUTE_RESEND_PERIOD = 10  # updates (seconds); a restarted mapsd gets the route within this
RECOMPUTE_HOLD = 10  # updates (seconds) between route requests
# rides out an overpass or a few lost fixes; after this the last position no longer says which limit applies
GPS_SPEED_LIMIT_TIMEOUT = 5.0  # seconds since the last usable fix


@dataclass(frozen=True)
class RouteRequest:
  generation: int
  destination: tuple[float, float]
  url: str
  params: dict[str, Any]


@dataclass(frozen=True)
class RouteResult:
  generation: int
  destination: tuple[float, float]
  route: list[dict[str, Any]] | None = None
  route_geometry: list[np.ndarray] | None = None
  route_maxspeed: list[tuple[float, Any]] | None = None
  status_code: int | None = None
  response_text: str | None = None
  request_exception: requests.exceptions.RequestException | None = None
  unexpected_exception: Exception | None = None
  empty: bool = False


def parse_maxspeed_annotation(entry: Any) -> tuple[float, Any]:
  """Parse a single Mapbox maxspeed annotation entry into (speed_limit_ms, SpeedLimitSign)."""
  if not isinstance(entry, dict) or entry.get('unknown') or entry.get('none'):
    return 0.0, SpeedLimitSign.mutcd

  speed = entry.get('speed')
  unit = entry.get('unit')
  if not isinstance(speed, (int, float)) or isinstance(speed, bool) or speed <= 0 or not isinstance(unit, str):
    return 0.0, SpeedLimitSign.mutcd

  unit_lower = unit.lower()
  if unit_lower == 'mph':
    return float(speed * CV.MPH_TO_MS), SpeedLimitSign.mutcd
  if unit_lower == 'km/h':
    return float(speed * CV.KPH_TO_MS), SpeedLimitSign.vienna
  return 0.0, SpeedLimitSign.mutcd


def set_banner(instruction, banners, distance_to_maneuver):
  """Fill the banner fields from the banner to show now: the last one still ahead of the ego, else the first."""
  if not banners:
    return
  banner = next((b for b in reversed(banners) if distance_to_maneuver < b['distanceAlongGeometry']), banners[0])
  instruction.showFull = distance_to_maneuver < banner['distanceAlongGeometry']
  primary = banner['primary']
  instruction.maneuverPrimaryText = primary.get('text') or ''
  instruction.maneuverType = primary.get('type') or ''
  instruction.maneuverModifier = primary.get('modifier') or ''
  if banner.get('secondary') is not None:
    instruction.maneuverSecondaryText = banner['secondary']['text']


class RouteEngine:
  def __init__(self, sm, pm, params=None):
    self.sm = sm
    self.pm = pm
    self.params = params if params is not None else Params()

    self.last_position: tuple[float, float] | None = None  # (longitude, latitude)
    self.last_bearing: float | None = None
    self.last_fix_time: float | None = None  # monotonic

    self.nav_destination: tuple[float, float] | None = None
    self.step_idx: int | None = None
    self.route: list[dict[str, Any]] | None = None
    self.route_geometry: list[np.ndarray] | None = None  # an (n, 2) array of (longitude, latitude) per step
    self.route_maxspeed: list[tuple[float, Any]] | None = None
    self.step_segment_offsets: list[int] | None = None

    self.recompute_hold = 0
    self.reroute_counter = 0

    self.mapbox_token = os.environ.get("MAPBOX_TOKEN")
    self.api = Api(self.params.get("DongleId")) if self.mapbox_token is None else None
    self.mapbox_host = "https://api.mapbox.com" if self.mapbox_token is not None else API_HOST.rstrip('/') + '/v1/nav'

    self._worker_cond = threading.Condition()
    self._request_generation = 0
    self._pending_request: RouteRequest | None = None
    self._in_flight_generation: int | None = None
    self._in_flight_destination: tuple[float, float] | None = None
    self._completed_result: RouteResult | None = None
    self._closed = False
    self._worker = threading.Thread(target=self._route_worker, name="navd-route-worker", daemon=True)
    self._worker.start()

  def close(self, timeout: float = 1.0):
    with self._worker_cond:
      self._closed = True
      self._request_generation += 1
      self._pending_request = None
      self._completed_result = None
      self._worker_cond.notify_all()
    if self._worker.is_alive() and threading.current_thread() is not self._worker:
      self._worker.join(timeout=timeout)

  def wait_for_route(self, timeout: float | None = None, generation: int | None = None) -> bool:
    """Wait until pending/in-flight route fetches finish (used by synchronous callers and tests)."""
    with self._worker_cond:
      if generation is None:
        return self._worker_cond.wait_for(
          lambda: self._closed or (self._pending_request is None and self._in_flight_generation is None),
          timeout=timeout,
        )
      return self._worker_cond.wait_for(
        lambda: self._closed or (
          (self._pending_request is None or self._pending_request.generation != generation)
          and self._in_flight_generation != generation
        ),
        timeout=timeout,
      )

  def _invalidate_pending_requests(self):
    with self._worker_cond:
      self._request_generation += 1
      self._pending_request = None
      self._completed_result = None

  def _pending_destination(self) -> tuple[float, float] | None:
    with self._worker_cond:
      if self._pending_request is not None:
        return self._pending_request.destination
      if self._in_flight_generation == self._request_generation:
        return self._in_flight_destination
      return None

  def _route_worker(self):
    while True:
      with self._worker_cond:
        self._worker_cond.wait_for(lambda: self._closed or self._pending_request is not None)
        if self._closed:
          return
        req = self._pending_request
        assert req is not None
        self._pending_request = None
        self._in_flight_generation = req.generation
        self._in_flight_destination = req.destination

      result = self._fetch_route(req)

      with self._worker_cond:
        self._in_flight_generation = None
        self._in_flight_destination = None
        if not self._closed and result.generation == self._request_generation:
          self._completed_result = result
        self._worker_cond.notify_all()

  @staticmethod
  def _fetch_route(req: RouteRequest) -> RouteResult:
    status_code: int | None = None
    response_text: str | None = None
    try:
      resp = requests.get(req.url, params=req.params, timeout=10)
      status_code = resp.status_code
      if status_code != 200:
        response_text = resp.text
      resp.raise_for_status()

      r = resp.json()
      if len(r['routes']):
        leg = r['routes'][0]['legs'][0]
        route = leg['steps']
        route_geometry = [np.array(step['geometry']['coordinates'], dtype=np.float64).reshape((-1, 2)) for step in route]
        raw_maxspeed = (leg.get('annotation') or {}).get('maxspeed') or []
        route_maxspeed = [parse_maxspeed_annotation(entry) for entry in raw_maxspeed]
        return RouteResult(
          generation=req.generation,
          destination=req.destination,
          route=route,
          route_geometry=route_geometry,
          route_maxspeed=route_maxspeed,
          status_code=status_code,
          response_text=response_text,
        )
      return RouteResult(
        generation=req.generation,
        destination=req.destination,
        status_code=status_code,
        response_text=response_text,
        empty=True,
      )
    except requests.exceptions.RequestException as exc:
      return RouteResult(
        generation=req.generation,
        destination=req.destination,
        status_code=status_code,
        response_text=response_text,
        request_exception=exc,
      )
    except Exception as exc:
      return RouteResult(
        generation=req.generation,
        destination=req.destination,
        status_code=status_code,
        response_text=response_text,
        unexpected_exception=exc,
      )

  def _poll_route_result(self, check_destination: bool = True):
    with self._worker_cond:
      result = self._completed_result
      if result is None:
        return
      self._completed_result = None
      if result.generation != self._request_generation:
        return

    if check_destination:
      destination = self.params.get("NavDestination")
      if destination is None:
        return
      current_destination = (destination['longitude'], destination['latitude'])
      if current_destination != result.destination:
        return

    if result.status_code is not None and result.status_code != 200:
      cloudlog.event("API request failed", status_code=result.status_code, text=result.response_text, error=True)

    if result.request_exception is not None:
      try:
        raise result.request_exception
      except requests.exceptions.RequestException:
        cloudlog.exception("failed to get route")
      self.clear_route()
    elif result.unexpected_exception is not None:
      raise result.unexpected_exception
    elif result.empty:
      cloudlog.warning("Got empty route response")
      self.clear_route()
    else:
      self.route = result.route
      self.route_geometry = result.route_geometry
      self.route_maxspeed = result.route_maxspeed
      self.step_segment_offsets = []
      offset = 0
      for geom in (self.route_geometry or []):
        self.step_segment_offsets.append(offset)
        offset += max(len(geom) - 1, 0)
      self.step_idx = 0
      self.nav_destination = result.destination

  def update(self):
    self.sm.update(0)

    source = latest_gps_source(self.sm)
    if source is not None:
      gps = self.sm[source]
      self.last_position, self.last_bearing = (gps.longitude, gps.latitude), gps.bearingDeg
      self.last_fix_time = self.sm.recv_time[source]
    route = self.route
    try:
      self._poll_route_result()
      self.recompute_route(gps_ok=source is not None)
      self.send_instruction()
    except Exception:
      cloudlog.exception("navd.failed_to_compute")
    # mapsd dedupes repeats, so a periodic resend is how a restarted mapsd gets the route
    if self.route is not route or self.sm.frame % ROUTE_RESEND_PERIOD == 0:
      self.send_route()

  def recompute_route(self, gps_ok: bool):
    if self.last_position is None:
      return

    destination = self.params.get("NavDestination")
    if destination is None:
      self.clear_route()
      self.recompute_hold = 0
      return
    new_destination = (destination['longitude'], destination['latitude'])

    # Don't recompute when GPS drifts in tunnels
    if not gps_ok and self.step_idx is not None:
      return

    pending_destination = self._pending_destination()
    if pending_destination is not None:
      if new_destination == pending_destination:
        return
      self.recompute_hold = RECOMPUTE_HOLD
      self._request_route(new_destination)
      self.reroute_counter = 0
      return

    self.recompute_hold -= 1
    if (self.should_recompute() or new_destination != self.nav_destination) and self.recompute_hold <= 0:
      self.recompute_hold = RECOMPUTE_HOLD
      self._request_route(new_destination)
      self.reroute_counter = 0

  def _request_route(self, destination: tuple[float, float]) -> int:
    assert self.last_position is not None
    cloudlog.warning(f"Calculating route {self.last_position} -> {destination}")

    lang = self.params.get('LanguageSetting')
    if lang is not None:
      lang = lang.replace('main_', '')

    token = self.mapbox_token
    if self.api is not None:
      token = self.api.get_token()

    params: dict[str, Any] = {
      'access_token': token,
      'geometries': 'geojson',
      'overview': 'full',
      'steps': 'true',
      'banner_instructions': 'true',
      'alternatives': 'false',
      'annotations': 'maxspeed',
      'language': lang,
    }
    if self.last_bearing is not None:
      params['bearings'] = f"{(self.last_bearing + 360) % 360:.0f},90;"

    coords_str = ';'.join(f'{lon},{lat}' for lon, lat in (self.last_position, destination))
    url = self.mapbox_host + '/directions/v5/mapbox/driving-traffic/' + coords_str

    with self._worker_cond:
      if self._closed:
        return self._request_generation
      self._request_generation += 1
      generation = self._request_generation
      self._pending_request = RouteRequest(
        generation=generation,
        destination=destination,
        url=url,
        params=params,
      )
      self._completed_result = None
      self._worker_cond.notify_all()
      return generation

  def calculate_route(self, destination):
    generation = self._request_route(destination)
    self.wait_for_route(generation=generation)
    self._poll_route_result(check_destination=False)

  def send_instruction(self):
    msg = messaging.new_message('navInstruction', valid=True)

    if self.step_idx is None:
      msg.valid = False
      self.pm.send('navInstruction', msg)
      return

    assert self.route is not None and self.route_geometry is not None and self.last_position is not None and self.nav_destination is not None
    step = self.route[self.step_idx]
    along_geometry, _, segment_idx = along_path_with_segment(self.route_geometry[self.step_idx], self.last_position)
    distance_to_maneuver_along_geometry = step['distance'] - along_geometry

    # Banner instructions are for the following maneuver step, don't use empty last step
    banner_step = step
    if not len(banner_step['bannerInstructions']) and self.step_idx == len(self.route) - 1:
      banner_step = self.route[max(self.step_idx - 1, 0)]

    # Current instruction
    msg.navInstruction.maneuverDistance = distance_to_maneuver_along_geometry
    set_banner(msg.navInstruction, banner_step['bannerInstructions'], distance_to_maneuver_along_geometry)

    # Current speed limit from Mapbox leg maxspeed annotations
    speed_limit, speed_limit_sign = 0.0, SpeedLimitSign.mutcd
    if self.route_maxspeed and self.step_segment_offsets is not None and self.step_idx < len(self.step_segment_offsets):
      maxspeed_idx = self.step_segment_offsets[self.step_idx] + segment_idx
      if 0 <= maxspeed_idx < len(self.route_maxspeed):
        speed_limit, speed_limit_sign = self.route_maxspeed[maxspeed_idx]
    # directions keep going from the last position (tunnels), but its speed limit goes stale
    gps_lost = self.last_fix_time is not None and time.monotonic() - self.last_fix_time > GPS_SPEED_LIMIT_TIMEOUT
    msg.navInstruction.speedLimit = 0.0 if gps_lost else speed_limit
    msg.navInstruction.speedLimitSign = speed_limit_sign

    # Total remaining distance and time: the rest of this step, then every step after it
    remaining = 1.0 - along_geometry / max(step['distance'], 1)
    future = self.route[self.step_idx + 1:]
    msg.navInstruction.distanceRemaining = step['distance'] * remaining + sum(s['distance'] for s in future)
    msg.navInstruction.timeRemaining = step['duration'] * remaining + sum(s['duration'] for s in future)

    self.pm.send('navInstruction', msg)

    # Transition to next route segment
    if distance_to_maneuver_along_geometry < -MANEUVER_TRANSITION_THRESHOLD:
      if self.step_idx + 1 < len(self.route):
        self.step_idx += 1
        self.recompute_hold = 0
      else:
        cloudlog.warning("Destination reached")

        # Clear route if driving away from destination
        if np.linalg.norm(local_meters(self.last_position, self.nav_destination)) > REROUTE_DISTANCE:
          self.params.remove("NavDestination")
          self.clear_route()

  def send_route(self):
    coords = np.concatenate(self.route_geometry) if self.route_geometry is not None else np.empty((0, 2))
    msg = messaging.new_message('navRoute', valid=True)
    msg.navRoute.coordinates = [{'longitude': lon, 'latitude': lat} for lon, lat in coords.tolist()]
    self.pm.send('navRoute', msg)

  def clear_route(self):
    self.route = None
    self.route_geometry = None
    self.route_maxspeed = None
    self.step_segment_offsets = None
    self.step_idx = None
    self.nav_destination = None
    self._invalidate_pending_requests()

  def should_recompute(self):
    if self.step_idx is None:
      return True

    assert self.route is not None and self.route_geometry is not None and self.last_position is not None
    # Don't recompute in last segment, assume destination is reached
    if self.step_idx == len(self.route) - 1:
      return False

    # TODO: Check for going wrong way in segment
    if along_path(self.route_geometry[self.step_idx], self.last_position)[1] > REROUTE_DISTANCE:
      self.reroute_counter += 1
    else:
      self.reroute_counter = 0
    return self.reroute_counter > REROUTE_COUNTER_MIN


def main():
  pm = messaging.PubMaster(['navInstruction', 'navRoute'])
  sm = messaging.SubMaster(['gpsLocation', 'gpsLocationExternal'])

  rk = Ratekeeper(1.0)
  route_engine = RouteEngine(sm, pm)
  try:
    while True:
      route_engine.update()
      rk.keep_time()
  finally:
    route_engine.close()


if __name__ == "__main__":
  main()
