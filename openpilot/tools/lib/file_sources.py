from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

from openpilot.tools.lib.comma_car_segments import get_urls as get_comma_segments_urls
from openpilot.tools.lib.openpilotci import get_url
from openpilot.tools.lib.filereader import DATA_ENDPOINT, file_exists, internal_source_available
from openpilot.tools.lib.route import Route, SegmentRange, FileName

# When passed a tuple of file names, each source will return the first that exists (rlog.zst, rlog.bz2)
FileNames = tuple[str, ...]
Source = Callable[[SegmentRange, list[int], FileNames], dict[int, str]]

InternalUnavailableException = Exception("Internal source not available")
EVAL_SOURCE_MAX_WORKERS = 16


def comma_api_source(sr: SegmentRange, seg_idxs: list[int], fns: FileNames, /) -> dict[int, str]:
  route = Route(sr.route_name)

  # comma api will have already checked if the file exists
  if fns == FileName.RLOG:
    return {seg: route.log_paths()[seg] for seg in seg_idxs if route.log_paths()[seg] is not None}
  else:
    return {seg: route.qlog_paths()[seg] for seg in seg_idxs if route.qlog_paths()[seg] is not None}


def internal_source(sr: SegmentRange, seg_idxs: list[int], fns: FileNames, /, endpoint_url: str = DATA_ENDPOINT) -> dict[int, str]:
  if not internal_source_available(endpoint_url):
    raise InternalUnavailableException

  def get_internal_url(sr: SegmentRange, seg, file):
    return f"{endpoint_url.rstrip('/')}/{sr.dongle_id}/{sr.log_id}/{seg}/{file}"

  return eval_source({seg: [get_internal_url(sr, seg, fn) for fn in fns] for seg in seg_idxs})


def openpilotci_source(sr: SegmentRange, seg_idxs: list[int], fns: FileNames, /) -> dict[int, str]:
  return eval_source({seg: [get_url(sr.route_name, seg, fn) for fn in fns] for seg in seg_idxs})


def comma_car_segments_source(sr: SegmentRange, seg_idxs: list[int], fns: FileNames, /) -> dict[int, str]:
  files: dict[int, list[str] | str] = dict(get_comma_segments_urls(sr.route_name, seg_idxs))
  return eval_source(files)


def _find_first_valid(urls: list[str] | str) -> str | None:
  if isinstance(urls, str):
    urls = [urls]

  # Return first valid file URL
  for url in urls:
    if file_exists(url):
      return url
  return None


def eval_source(files: dict[int, list[str] | str]) -> dict[int, str]:
  # Returns valid file URLs given a list of possible file URLs for each segment (e.g. rlog.bz2, rlog.zst)
  valid_files: dict[int, str] = {}

  if len(files) <= 1:
    for seg_idx, urls in files.items():
      valid_url = _find_first_valid(urls)
      if valid_url is not None:
        valid_files[seg_idx] = valid_url
    return valid_files

  with ThreadPoolExecutor(max_workers=min(EVAL_SOURCE_MAX_WORKERS, len(files))) as executor:
    for seg_idx, valid_url in zip(files.keys(), executor.map(_find_first_valid, files.values()), strict=True):
      if valid_url is not None:
        valid_files[seg_idx] = valid_url

  return valid_files
