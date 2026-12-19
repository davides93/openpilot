from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
import os
import requests

COMMA_CAR_SEGMENTS_MAX_WORKERS = 16


# Forks with additional car support can fork the commaCarSegments repo on huggingface or host the LFS files themselves
COMMA_CAR_SEGMENTS_REPO = os.environ.get("COMMA_CAR_SEGMENTS_REPO", "https://huggingface.co/datasets/commaai/commaCarSegments")
COMMA_CAR_SEGMENTS_BRANCH = os.environ.get("COMMA_CAR_SEGMENTS_BRANCH", "main")
COMMA_CAR_SEGMENTS_LFS_INSTANCE = os.environ.get("COMMA_CAR_SEGMENTS_LFS_INSTANCE", COMMA_CAR_SEGMENTS_REPO)

def get_comma_car_segments_database():
  from opendbc.car.fingerprints import MIGRATION

  database = requests.get(get_repo_raw_url("database.json"), timeout=30).json()

  ret = {}
  for platform in database:
    # TODO: remove this when commaCarSegments is updated to remove selector
    ret[MIGRATION.get(platform, platform)] = [s.rstrip('/s') for s in database[platform]]

  return ret


# Helpers related to interfacing with the commaCarSegments repository, which contains a collection of public segments for users to perform validation on.

def parse_lfs_pointer(text):
  header, lfs_version = text.splitlines()[0].split(" ")
  assert header == "version"
  assert lfs_version == "https://git-lfs.github.com/spec/v1"

  header, oid_raw = text.splitlines()[1].split(" ")
  assert header == "oid"
  header, oid = oid_raw.split(":")
  assert header == "sha256"

  header, size = text.splitlines()[2].split(" ")
  assert header == "size"

  return oid, size

def get_lfs_file_urls(objects: Sequence[tuple[str, int | str]]) -> dict[tuple[str, int], str]:
  if not objects:
    return {}

  unique_objects = list(dict.fromkeys((oid, int(size)) for oid, size in objects))
  data = {
    "operation": "download",
    "transfers": ["basic"],
    "objects": [{"oid": oid, "size": size} for oid, size in unique_objects],
    "hash_algo": "sha256",
  }

  headers = {
    "Accept": "application/vnd.git-lfs+json",
    "Content-Type": "application/vnd.git-lfs+json",
  }

  response = requests.post(f"{COMMA_CAR_SEGMENTS_LFS_INSTANCE}.git/info/lfs/objects/batch", json=data, headers=headers, timeout=30)

  assert response.ok

  resp_objects = response.json()["objects"]
  urls: dict[tuple[str, int], str] = {}
  for idx, obj in enumerate(resp_objects):
    if "error" in obj:
      continue
    href = obj.get("actions", {}).get("download", {}).get("href")
    if href is None:
      continue
    if "oid" in obj and "size" in obj:
      key = (obj["oid"], int(obj["size"]))
    elif idx < len(unique_objects):
      key = unique_objects[idx]
    else:
      continue
    urls[key] = href
  return urls


def get_lfs_file_url(oid, size):
  data = {
    "operation": "download",
    "transfers": [ "basic" ],
    "objects": [
      {
        "oid": oid,
        "size": int(size)
      }
    ],
    "hash_algo": "sha256"
  }

  headers = {
    "Accept": "application/vnd.git-lfs+json",
    "Content-Type": "application/vnd.git-lfs+json"
  }

  response = requests.post(f"{COMMA_CAR_SEGMENTS_LFS_INSTANCE}.git/info/lfs/objects/batch", json=data, headers=headers, timeout=30)

  assert response.ok

  obj = response.json()["objects"][0]

  assert "error" not in obj, obj

  return obj["actions"]["download"]["href"]

def get_repo_raw_url(path):
  if "huggingface" in COMMA_CAR_SEGMENTS_REPO:
    return f"{COMMA_CAR_SEGMENTS_REPO}/raw/{COMMA_CAR_SEGMENTS_BRANCH}/{path}"


def _probe_repo_path(path: str) -> tuple[str, tuple[str, int] | str]:
  raw_url = get_repo_raw_url(path)
  response = requests.head(raw_url, timeout=30)

  if "text/plain" in response.headers.get("content-type", ""):
    # This is an LFS pointer, so fetch pointer metadata to resolve via LFS batch API
    response = requests.get(raw_url, timeout=30)
    assert response.status_code == 200
    oid, size = parse_lfs_pointer(response.text)
    return ("lfs", (oid, int(size)))
  else:
    # File has not been uploaded to LFS yet
    # (either we are on a fork where the data hasn't been pushed to LFS yet, or the CI job to push hasn't finished)
    return ("raw", raw_url)


def get_repo_urls(paths: list[str]) -> list[str | None]:
  if not paths:
    return []

  if len(paths) == 1:
    probed = [_probe_repo_path(paths[0])]
  else:
    with ThreadPoolExecutor(max_workers=min(COMMA_CAR_SEGMENTS_MAX_WORKERS, len(paths))) as executor:
      probed = list(executor.map(_probe_repo_path, paths))

  lfs_objects = [value for kind, value in probed if kind == "lfs" and isinstance(value, tuple)]
  lfs_urls = get_lfs_file_urls(lfs_objects) if lfs_objects else {}

  resolved: list[str | None] = []
  for kind, value in probed:
    if kind == "lfs" and isinstance(value, tuple):
      resolved.append(lfs_urls.get(value))
    elif isinstance(value, str):
      resolved.append(value)
    else:
      resolved.append(None)
  return resolved


def get_repo_url(path):
  # Automatically switch to LFS if we are requesting a file that is stored in LFS
  kind, value = _probe_repo_path(path)
  if kind == "lfs" and isinstance(value, tuple):
    oid, size = value
    return get_lfs_file_url(oid, size)
  return value


def get_url(route, segment, file="rlog.zst"):
  return get_repo_url(f"segments/{route.replace('|', '/')}/{segment}/{file}")


def get_urls(route, segments, file="rlog.zst") -> dict[int, str]:
  seg_list = list(segments)
  paths = [f"segments/{route.replace('|', '/')}/{segment}/{file}" for segment in seg_list]
  urls = get_repo_urls(paths)
  return {segment: url for segment, url in zip(seg_list, urls, strict=True) if url is not None}
