import importlib
import json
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


def test_mobile_replay_sync_phases_and_layout():
  with pw.sync_playwright() as p:
    b = p.chromium.launch()
    page = b.new_page(viewport={"width": 375, "height": 667})
    page.goto(INDEX.as_uri())

    # Initial simulation safety notice is visible and separate from #hp
    assert "Solo simulazione" in page.locator(".subtitle").inner_text()
    assert page.locator("#hp").inner_text() in {"FRENA", "ACCELERA", "MANTIENI"}

    # Switching #scenario updates status, summary, and HUD immediately without clicking #sample
    page.select_option("#scenario", "braking")
    assert "Rallentamento e sosta" in page.locator("#replay-status").inner_text()
    assert "-2.6 m/s²" in page.locator("#trace-summary").inner_text()
    assert page.locator("#replay-status").get_attribute("role") == "status"

    # Seeking to braking peak renders FRENA, and straight acceleration renders ACCELERA / MANTIENI
    page.locator("#seek").evaluate("el => { el.value = '8.5'; el.dispatchEvent(new Event('input')); }")
    assert page.locator("#hp").inner_text() == "FRENA"
    assert "Solo simulazione" in page.locator(".subtitle").inner_text()

    page.select_option("#scenario", "straight")
    assert "Tratto rettilineo" in page.locator("#replay-status").inner_text()
    page.locator("#seek").evaluate("el => { el.value = '2.5'; el.dispatchEvent(new Event('input')); }")
    assert page.locator("#hp").inner_text() == "ACCELERA"
    page.locator("#seek").evaluate("el => { el.value = '10'; el.dispatchEvent(new Event('input')); }")
    assert page.locator("#hp").inner_text() == "MANTIENI"

    # Near-zero negative steering never renders -0°
    page.evaluate("window.setCommand({steer_deg: -0.2, accel: -0.02, phase: 'MANTIENI'})")
    assert page.locator("#hs").inner_text() == "Volante 0°"
    assert page.locator("#ha").inner_text() == "0.0 m/s²"

    # Mobile layout invariants at 375x667
    metrics = page.evaluate("""() => {
      const wheel = document.getElementById('wheel').getBoundingClientRect();
      const accel = document.querySelector('.accel-bar').getBoundingClientRect();
      const stage = getComputedStyle(document.querySelector('.video-stage'));
      const clockBefore = document.getElementById('clock').getBoundingClientRect().x;
      return {
        wheelW: Math.round(wheel.width),
        accelW: Math.round(accel.width),
        overflow: stage.overflow,
        radius: stage.borderTopLeftRadius,
        clockBefore,
      };
    }""")
    assert metrics["wheelW"] == 64
    assert metrics["accelW"] == 18
    assert metrics["overflow"] == "hidden"
    assert metrics["radius"] == "16px"

    # Clock shifts 0px when toggling Play / Pause
    page.click("#play")
    clock_playing = page.evaluate("document.getElementById('clock').getBoundingClientRect().x")
    assert abs(clock_playing - metrics["clockBefore"]) < 0.01
    page.click("#play")
    clock_paused = page.evaluate("document.getElementById('clock').getBoundingClientRect().x")
    assert abs(clock_paused - metrics["clockBefore"]) < 0.01

    b.close()


def test_mobile_upload_errors_and_file_input_reset(tmp_path):
  bad_log = tmp_path / "sample.jsonl"
  bad_log.write_text("not-json\n")

  with pw.sync_playwright() as p:
    b = p.chromium.launch()
    page = b.new_page(viewport={"width": 375, "height": 667})
    page.goto(INDEX.as_uri())

    normal_color = page.evaluate("getComputedStyle(document.getElementById('replay-status')).color")

    # Upload invalid JSONL: alert role, distinct error color, cleared summary, disabled controls
    page.set_input_files("#trace", str(bad_log))
    page.wait_for_function("document.getElementById('replay-status').getAttribute('role') === 'alert'")
    error_color = page.evaluate("getComputedStyle(document.getElementById('replay-status')).color")
    assert error_color != normal_color
    assert "non valido" in page.locator("#replay-status").inner_text()
    assert page.locator("#trace-summary").inner_text() == ""
    assert page.locator("#play").is_disabled()
    assert page.locator("#seek").is_disabled()
    assert page.locator("#trace").input_value() == ""

    # Overwrite the same filename with zero-cmd JSONL and re-select it
    bad_log.write_text(json.dumps({"t": 0.0, "type": "meta", "d": {"format": 1}}) + "\n")
    page.set_input_files("#trace", str(bad_log))
    page.wait_for_function("document.getElementById('replay-status').textContent.includes('almeno due')")
    assert page.locator("#replay-status").get_attribute("role") == "alert"
    assert page.locator("#trace-summary").inner_text() == ""
    assert page.locator("#play").is_disabled()
    assert page.locator("#seek").is_disabled()
    assert page.locator("#trace").input_value() == ""

    # Overwrite same filename with valid cmd events and re-select it
    bad_log.write_text(
      json.dumps({"t": 0.0, "type": "cmd", "d": {"steer_deg": 5.0, "accel": -1.0}}) + "\n" +
      json.dumps({"t": 1.0, "type": "cmd", "d": {"steer_deg": -5.0, "accel": 0.8}}) + "\n"
    )
    page.set_input_files("#trace", str(bad_log))
    page.wait_for_function("document.getElementById('replay-status').getAttribute('role') === 'status'")
    assert "Replay locale · 2 campioni" in page.locator("#replay-status").inner_text()
    assert page.locator("#hp").inner_text() == "FRENA"
    assert not page.locator("#play").is_disabled()
    assert not page.locator("#seek").is_disabled()
    assert page.locator("#trace").input_value() == ""

    # Switching scenario clears any stale file input and restores synthetic scenario
    page.select_option("#scenario", "braking")
    assert "Rallentamento e sosta" in page.locator("#replay-status").inner_text()
    assert page.locator("#trace").input_value() == ""

    b.close()


def test_mobile_capture_stop_error_downloads_and_url_revocation():
  with pw.sync_playwright() as p:
    b = p.chromium.launch(args=["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream"])
    ctx = b.new_context(
      viewport={"width": 375, "height": 667},
      geolocation={"latitude": 45.46, "longitude": 9.19},
      permissions=["geolocation", "camera"],
    )
    page = ctx.new_page()
    page.add_init_script("""(() => {
      window.__createdUrls = [];
      window.__revokedUrls = [];
      const origCreate = URL.createObjectURL.bind(URL);
      const origRevoke = URL.revokeObjectURL.bind(URL);
      URL.createObjectURL = blob => {
        const u = origCreate(blob);
        window.__createdUrls.push(u);
        return u;
      };
      URL.revokeObjectURL = url => {
        window.__revokedUrls.push(url);
        return origRevoke(url);
      };
    })();""")
    page.goto(INDEX.as_uri())

    # 1st capture: start, verify HUD override, click stop (immediate disable), verify cleanup & links
    page.click("#start")
    page.wait_for_function("!document.getElementById('stop').disabled")
    assert page.locator("#hp").inner_text() == "Acquisizione · nessuna inferenza"
    page.wait_for_timeout(400)

    stop_disabled_immediately = page.evaluate("""() => {
      const btn = document.getElementById('stop');
      btn.click();
      return btn.disabled;
    }""")
    assert stop_disabled_immediately is True
    page.wait_for_function("window.__lastLog && document.querySelectorAll('#downloads a').length === 2")

    assert page.evaluate("document.getElementById('v').srcObject === null")
    assert page.locator("#hp").inner_text() in {"FRENA", "ACCELERA", "MANTIENI"}
    links = page.locator("#downloads a")
    assert links.count() == 2
    assert links.nth(0).get_attribute("download").endswith(".jsonl")
    assert links.nth(1).get_attribute("download").endswith((".webm", ".mp4"))
    first_urls = page.evaluate("window.__createdUrls.slice()")
    assert len(first_urls) == 2

    # 2nd capture revokes previous 2 object URLs
    page.click("#start")
    page.wait_for_function("!document.getElementById('stop').disabled")
    page.wait_for_timeout(300)
    page.click("#stop")
    page.wait_for_function("window.__revokedUrls.length === 2")
    revoked = page.evaluate("window.__revokedUrls.slice()")
    assert set(first_urls) == set(revoked)

    # Simulated capture failure clears srcObject and restores replay HUD
    page.evaluate("""() => {
      navigator.mediaDevices.getUserMedia = () => Promise.reject(new Error('denied'));
    }""")
    page.click("#start")
    page.wait_for_function("document.getElementById('st').textContent.includes('non disponibile')")
    assert page.evaluate("document.getElementById('v').srcObject === null")
    assert page.locator("#hp").inner_text() in {"FRENA", "ACCELERA", "MANTIENI"}
    assert not page.locator("#start").is_disabled()
    assert page.locator("#stop").is_disabled()
    assert not page.locator("#replay").is_disabled()

    b.close()


def _log_and_video(pair):
  # The browser may report the two downloads in either order: tell them apart by extension
  by_ext = {Path(d.suggested_filename).suffix: d for d in pair}
  log = by_ext.pop(".jsonl")
  (ext, video), = by_ext.items()
  assert ext in (".webm", ".mp4")
  assert Path(log.suggested_filename).stem == Path(video.suggested_filename).stem
  return log, video


def test_mobile_capture_stop_saves_both_files_without_extra_taps():
  with pw.sync_playwright() as p:
    b = p.chromium.launch(args=["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream"])
    ctx = b.new_context(geolocation={"latitude": 45.46, "longitude": 9.19}, permissions=["geolocation", "camera"])
    page = ctx.new_page()
    downloads = []
    page.on("download", lambda d: downloads.append(d))
    page.goto(INDEX.as_uri())

    # Two recordings in a row: each one is saved by "Stop e salva" alone, so the second cannot lose the first
    for expected in (2, 4):
      page.click("#start")
      page.wait_for_function("!document.getElementById('stop').disabled")
      page.wait_for_timeout(1200)
      page.click("#stop")
      page.wait_for_function("!document.getElementById('start').disabled")
      page.wait_for_timeout(500)
      assert len(downloads) == expected
      log, video = _log_and_video(downloads[-2:])
      assert Path(log.path()).read_text() == page.evaluate("window.__lastLog")
      assert Path(video.path()).stat().st_size > 0
      # The links stay as a fallback if the browser blocks the automatic download
      assert page.locator("#downloads a").count() == 2

    b.close()


@pytest.mark.parametrize("ending", [
  "rec.stop()",  # the recorder stops by itself
  "stream.getTracks().forEach(t => t.stop())",  # the camera track ends
  "rec.stop = () => { throw new Error('boom') }",
  "rec.onstop = null; rec.stop()",  # already stopped, and no stop event left to come
])
def test_mobile_capture_is_saved_once_however_the_recorder_ends(ending):
  with pw.sync_playwright() as p:
    b = p.chromium.launch(args=["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream"])
    ctx = b.new_context(geolocation={"latitude": 45.46, "longitude": 9.19}, permissions=["geolocation", "camera"])
    page = ctx.new_page()
    downloads, errors = [], []
    page.on("download", lambda d: downloads.append(d))
    page.on("pageerror", lambda e: errors.append(e))
    page.goto(INDEX.as_uri())
    page.click("#start")
    page.wait_for_function("!document.getElementById('stop').disabled")
    page.wait_for_timeout(1500)

    page.evaluate("() => { " + ending + " }")
    page.wait_for_timeout(500)
    # "Stop e salva" afterwards: a no-op if the page has already saved by itself
    page.evaluate("document.getElementById('stop').click()")
    page.wait_for_function("!document.getElementById('start').disabled", timeout=5000)
    page.wait_for_timeout(500)
    assert len(downloads) == 2
    log, video = _log_and_video(downloads)
    assert Path(log.path()).read_text() == page.evaluate("window.__lastLog")
    assert Path(video.path()).stat().st_size > 0
    assert page.locator("#stop").is_disabled()
    assert page.locator("#st").inner_text().startswith("Salvato")
    assert page.evaluate("document.getElementById('v').srcObject === null && !window.__rec")

    # The page is ready for the next recording
    page.click("#start")
    page.wait_for_function("!document.getElementById('stop').disabled")
    page.wait_for_timeout(600)
    page.click("#stop")
    page.wait_for_function("!document.getElementById('start').disabled", timeout=5000)
    page.wait_for_timeout(500)
    assert len(downloads) == 4
    _log_and_video(downloads[2:])
    assert not errors
    b.close()


def test_mobile_capture_stop_right_as_the_recorder_stops_saves_once():
  with pw.sync_playwright() as p:
    b = p.chromium.launch(args=["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream"])
    ctx = b.new_context(geolocation={"latitude": 45.46, "longitude": 9.19}, permissions=["geolocation", "camera"])
    page = ctx.new_page()
    downloads = []
    page.on("download", lambda d: downloads.append(d))
    page.goto(INDEX.as_uri())
    page.click("#start")
    page.wait_for_function("!document.getElementById('stop').disabled")
    page.wait_for_timeout(600)
    page.evaluate("() => { rec.stop(); document.getElementById('stop').click() }")
    page.wait_for_function("!document.getElementById('start').disabled", timeout=5000)
    page.wait_for_timeout(800)
    assert len(downloads) == 2
    _, video = _log_and_video(downloads)
    assert Path(video.path()).stat().st_size > 0
    b.close()
