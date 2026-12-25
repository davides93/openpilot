import importlib
import os
from pathlib import Path

import pytest

from mobile_observer.core.jsonl_log import read_events

if os.environ.get("CI"):
  pw = importlib.import_module("playwright.sync_api")
else:
  pw = pytest.importorskip("playwright.sync_api")
INDEX = Path(__file__).parents[1] / "web" / "index.html"


def test_capture_page_produces_valid_log(tmp_path):
  with pw.sync_playwright() as p:
    b = p.chromium.launch(args=["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream"])
    ctx = b.new_context(geolocation={"latitude": 45.46, "longitude": 9.19}, permissions=["geolocation", "camera"])
    page = ctx.new_page()
    page.goto(INDEX.as_uri())
    page.click("#start")
    page.wait_for_timeout(2500)
    page.click("#stop")
    page.wait_for_function("window.__lastLog")
    text = page.evaluate("window.__lastLog")
    b.close()
  f = tmp_path / "o.jsonl"
  f.write_text(text)
  evs = list(read_events(f))
  assert evs[0]["type"] == "meta" and evs[0]["d"]["width"] > 0
  assert any(e["type"] == "gps" and "lat" in e["d"] for e in evs)


def test_accessibility_landmark_and_media_labels():
  with pw.sync_playwright() as p:
    b = p.chromium.launch()
    page = b.new_page()
    page.goto(INDEX.as_uri())
    assert page.locator("main").count() == 1
    assert page.locator("main h1").count() == 1
    assert page.locator("main #v").count() == 1
    assert page.locator("main #replay").count() == 1
    assert page.locator("main #st").count() == 1
    assert page.locator("main script").count() == 0
    assert page.locator("#wheel").get_attribute("aria-hidden") == "true"
    assert page.locator("#wheel").get_attribute("focusable") == "false"
    video_label = page.locator("#v").get_attribute("aria-label")
    assert video_label and video_label.strip() == "Anteprima video della fotocamera"
    b.close()
