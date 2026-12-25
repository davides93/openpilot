import os
from pathlib import Path

import pytest

from mobile_observer.core.jsonl_log import read_events

if os.environ.get("CI"):
  import playwright.sync_api as pw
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


def _get_ax_node(cdp, selector):
  doc = cdp.send("DOM.getDocument")
  node = cdp.send("DOM.querySelector", {"nodeId": doc["root"]["nodeId"], "selector": selector})
  assert node["nodeId"] != 0, f"Element {selector} not found"
  tree = cdp.send("Accessibility.getPartialAXTree", {"nodeId": node["nodeId"], "fetchRelatives": False})
  assert tree["nodes"], f"No AX nodes returned for {selector}"
  return tree["nodes"]


def test_live_regions_for_clock_and_recording_status():
  with pw.sync_playwright() as p:
    b = p.chromium.launch()
    ctx = b.new_context()
    page = ctx.new_page()
    cdp = ctx.new_cdp_session(page)
    page.goto(INDEX.as_uri())

    # Verify #st exposes a polite, atomic status live region on initial load.
    st_nodes = _get_ax_node(cdp, "#st")
    st_node = st_nodes[0]
    st_props = {prop["name"]: prop["value"]["value"] for prop in st_node.get("properties", [])}
    assert st_node["role"]["value"] == "status"
    assert st_props.get("live") == "polite"
    assert st_props.get("atomic") is True

    # Start replay and observe #clock DOM mutations and accessibility properties.
    page.evaluate("""() => {
      window.__clockMutations = 0;
      window.__clockTexts = new Set([document.getElementById('clock').textContent]);
      const obs = new MutationObserver(() => {
        window.__clockMutations += 1;
        window.__clockTexts.add(document.getElementById('clock').textContent);
      });
      obs.observe(document.getElementById('clock'), { childList: true, characterData: true, subtree: true });
    }""")
    page.click("#play")
    page.wait_for_timeout(1200)

    clock_nodes = _get_ax_node(cdp, "#clock")
    for node in clock_nodes:
      role = node.get("role", {}).get("value")
      props = {prop["name"]: prop["value"]["value"] for prop in node.get("properties", [])}
      assert role != "status"
      assert "live" not in props
      assert "atomic" not in props

    stats = page.evaluate("() => ({ mutations: window.__clockMutations, unique: window.__clockTexts.size - 1 })")
    assert stats["unique"] > 0
    assert stats["mutations"] == stats["unique"]

    page.click("#play")
    b.close()
