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


def test_hud_layout_and_text_resize():
  with pw.sync_playwright() as p:
    b = p.chromium.launch()
    page = b.new_page(viewport={"width": 320, "height": 568})
    page.goto(INDEX.as_uri())
    page.add_style_tag(content="html { font-size: 200%; }")
    page.click("#sample")
    metrics = page.evaluate(
      """() => {
        const video = document.getElementById('v').getBoundingClientRect();
        const hudEl = document.getElementById('hud');
        const hud = hudEl.getBoundingClientRect();
        const wheel = document.getElementById('wheel').getBoundingClientRect();
        const gaugeEl = document.getElementById('bar').parentElement;
        const gauge = gaugeEl.getBoundingClientRect();
        const fs = sel => parseFloat(getComputedStyle(document.querySelector(sel)).fontSize);
        const hudStyle = getComputedStyle(hudEl);
        const gaugeStyle = getComputedStyle(gaugeEl);
        const fieldsetStyle = getComputedStyle(document.getElementById('replay'));
        return {
          bodyFontSize: fs('body'),
          hsFontSize: fs('#hs'),
          haFontSize: fs('#ha'),
          hpFontSize: fs('#hp'),
          buttonFontSize: fs('#sample'),
          selectFontSize: fs('#scenario'),
          inputFontSize: fs('#trace'),
          videoBottom: video.bottom,
          hudTop: hud.top,
          hudPosition: hudStyle.position,
          hudBackground: hudStyle.backgroundColor,
          hudBorderColor: hudStyle.borderTopColor,
          gaugeBackground: gaugeStyle.backgroundColor,
          gaugeBorderColor: gaugeStyle.borderTopColor,
          fieldsetBorderColor: fieldsetStyle.borderTopColor,
          wheelWidth: wheel.width,
          gaugeWidth: gauge.width,
          scrollWidth: document.documentElement.scrollWidth,
          innerWidth: window.innerWidth,
        };
      }"""
    )
    b.close()

  for key in ("bodyFontSize", "hsFontSize", "haFontSize", "hpFontSize", "buttonFontSize", "selectFontSize", "inputFontSize"):
    assert metrics[key] == pytest.approx(32.0, abs=0.5), f"{key}={metrics[key]}"

  assert metrics["hudPosition"] != "absolute"
  assert metrics["hudTop"] >= metrics["videoBottom"]
  assert metrics["scrollWidth"] <= metrics["innerWidth"]
  assert metrics["wheelWidth"] == pytest.approx(64.0, abs=0.5)
  assert metrics["gaugeWidth"] == pytest.approx(18.0, abs=0.5)
  assert metrics["hudBackground"] == "rgb(22, 34, 44)"
  assert metrics["hudBorderColor"] == "rgb(110, 133, 148)"
  assert metrics["gaugeBackground"] == "rgb(16, 23, 29)"
  assert metrics["gaugeBorderColor"] == "rgb(138, 162, 178)"
  assert metrics["fieldsetBorderColor"] == "rgb(110, 133, 148)"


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
