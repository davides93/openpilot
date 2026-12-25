from pathlib import Path

import pytest

from mobile_observer.core.jsonl_log import read_events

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


def _active_focus_info(page):
  return page.evaluate("""() => {
    const el = document.activeElement;
    const style = getComputedStyle(el);
    return {
      id: el.id,
      tag: el.tagName,
      focusVisible: el.matches(':focus-visible'),
      outlineStyle: style.outlineStyle,
      outlineWidth: style.outlineWidth,
      outlineColor: style.outlineColor,
      outlineOffset: style.outlineOffset,
    };
  }""")


def test_dark_color_scheme_and_focus_visible_rings():
  with pw.sync_playwright() as p:
    b = p.chromium.launch(args=["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream"])
    ctx = b.new_context(geolocation={"latitude": 45.46, "longitude": 9.19}, permissions=["geolocation", "camera"])
    page = ctx.new_page()
    page.goto(INDEX.as_uri())

    assert page.evaluate("getComputedStyle(document.documentElement).colorScheme") == "dark"

    expected_controls = ["seek", "play", "scenario", "sample", "trace", "start"]
    visited = []
    for _ in expected_controls:
      page.keyboard.press("Tab")
      info = _active_focus_info(page)
      visited.append(info["id"])
      assert info["focusVisible"] is True
      assert info["outlineStyle"] == "solid"
      assert info["outlineWidth"] == "2px"
      assert info["outlineColor"] == "rgb(140, 229, 210)"
      assert info["outlineOffset"] == "2px"

    assert visited == expected_controls

    # Trigger recording via keyboard on #start so #stop becomes enabled and focused
    page.keyboard.press("Enter")
    page.wait_for_function("!document.getElementById('stop').disabled")
    stop_info = _active_focus_info(page)
    assert stop_info["id"] == "stop"
    assert stop_info["focusVisible"] is True
    assert stop_info["outlineStyle"] == "solid"
    assert stop_info["outlineWidth"] == "2px"
    assert stop_info["outlineColor"] == "rgb(140, 229, 210)"
    assert stop_info["outlineOffset"] == "2px"

    b.close()


def test_recording_button_focus_transitions():
  with pw.sync_playwright() as p:
    b = p.chromium.launch(args=["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream"])
    ctx = b.new_context(geolocation={"latitude": 45.46, "longitude": 9.19}, permissions=["geolocation", "camera"])
    page = ctx.new_page()
    page.goto(INDEX.as_uri())

    # 1. Keyboard start -> focus moves to #stop; keyboard stop -> focus returns to #start
    for _ in range(6):
      page.keyboard.press("Tab")
    assert page.evaluate("document.activeElement.id") == "start"

    page.keyboard.press("Enter")
    page.wait_for_function("!document.getElementById('stop').disabled")
    assert page.evaluate("document.activeElement.id") == "stop"
    assert page.evaluate("document.getElementById('start').disabled") is True

    page.wait_for_timeout(500)
    page.keyboard.press("Enter")
    page.wait_for_function("window.__lastLog")
    assert page.evaluate("document.activeElement.id") == "start"
    assert page.evaluate("document.getElementById('start').disabled") is False
    assert page.evaluate("document.getElementById('stop').disabled") is True

    # Synchronous repeated activation on #stop while stopping is guarded without errors
    page.evaluate("window.__lastLog = ''")
    page.keyboard.press("Enter")
    page.wait_for_function("!document.getElementById('stop').disabled")
    assert page.evaluate("document.activeElement.id") == "stop"
    page.evaluate("""() => {
      document.getElementById('stop').click();
      document.getElementById('stop').click();
    }""")
    page.wait_for_function("Boolean(window.__lastLog)")
    assert page.evaluate("document.activeElement.id") == "start"
    assert page.evaluate("document.getElementById('start').disabled") is False
    assert page.evaluate("document.getElementById('stop').disabled") is True

    # 2. Failed start keeps focus on #start and restores focus if dropped to document.body
    page.evaluate("""() => {
      navigator.mediaDevices.getUserMedia = async () => {
        document.activeElement?.blur();
        throw new DOMException('Permission denied', 'NotAllowedError');
      };
    }""")
    page.keyboard.press("Enter")
    page.wait_for_function("document.getElementById('st').textContent.includes('Acquisizione non disponibile')")
    assert page.evaluate("document.activeElement.id") == "start"
    assert page.evaluate("document.getElementById('start').disabled") is False
    assert page.evaluate("document.getElementById('stop').disabled") is True

    # 3. Do not steal focus if user tabs away while getUserMedia is pending
    page.evaluate("""() => {
      const other = document.createElement('button');
      other.id = 'other-control';
      other.textContent = 'Other';
      document.body.appendChild(other);
      const canvas = document.createElement('canvas');
      canvas.width = 64;
      canvas.height = 64;
      const fakeStream = canvas.captureStream(10);
      navigator.mediaDevices.getUserMedia = () => new Promise(resolve => {
        window.__resolveGUM = () => resolve(fakeStream);
      });
    }""")
    page.keyboard.press("Enter")
    page.wait_for_function("typeof window.__resolveGUM === 'function'")
    page.evaluate("document.getElementById('other-control').focus()")
    page.evaluate("window.__resolveGUM()")
    page.wait_for_function("!document.getElementById('stop').disabled")
    assert page.evaluate("document.activeElement.id") == "other-control"

    b.close()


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
