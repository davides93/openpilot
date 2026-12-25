import base64
from pathlib import Path
import tempfile
import types
import unittest
from unittest import mock

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt

from openpilot.tools.lib import maneuver_report


class _FakeCarParams:
  def __init__(self, data: dict):
    self._data = data

  def to_dict(self) -> dict:
    return dict(self._data)


class _FakeMsg:
  def __init__(self, which_name: str, alert_text1: str = '', alert_text2: str = ''):
    self._which = which_name
    if which_name == 'alertDebug':
      self.alertDebug = types.SimpleNamespace(alertText1=alert_text1, alertText2=alert_text2)

  def which(self) -> str:
    return self._which


class TestManeuverReportHelpers(unittest.TestCase):
  def test_format_car_params_filters_deprecated_keys(self):
    cp = _FakeCarParams({
      'carFingerprint': 'TEST_CAR',
      'steerRatio': 15.0,
      'legacyFieldDEPRECATED': 42,
    })
    formatted = maneuver_report.format_car_params(cp)
    self.assertTrue("'carFingerprint': 'TEST_CAR'" in formatted)
    self.assertTrue("'steerRatio': 15.0" in formatted)
    self.assertFalse('legacyFieldDEPRECATED' in formatted)

  def test_parse_report_args(self):
    args = maneuver_report.parse_report_args('Test desc', ['00000000--5f742174be'])
    self.assertEqual(args.route, '00000000--5f742174be')
    self.assertIsNone(args.description)

    args_with_desc = maneuver_report.parse_report_args('Test desc', ['dongle/route', 'my test note'])
    self.assertEqual(args_with_desc.route, 'dongle/route')
    self.assertEqual(args_with_desc.description, 'my test note')

  def test_load_route_logreader_remote_and_local(self):
    with mock.patch.object(maneuver_report, 'LogReader') as mock_lr:
      maneuver_report.load_route_logreader('dongle/00000000--abc', only_union_types=True)
      mock_lr.assert_called_once_with('dongle/00000000--abc', only_union_types=True)

    with mock.patch.object(maneuver_report, 'LogReader') as mock_lr:
      maneuver_report.load_route_logreader('dongle|00000000--abc', only_union_types=False)
      mock_lr.assert_called_once_with('dongle|00000000--abc', only_union_types=False)

    with (
      mock.patch.object(maneuver_report.Paths, 'log_root', return_value='/fake/logs'),
      mock.patch.object(maneuver_report.os, 'listdir', return_value=['00000000--abc--0', 'other--0', '00000000--abc--1']),
      mock.patch.object(maneuver_report, 'LogReader') as mock_lr,
    ):
      maneuver_report.load_route_logreader('00000000--abc', only_union_types=True)
      mock_lr.assert_called_once_with(
        ['/fake/logs/00000000--abc--0/rlog.zst', '/fake/logs/00000000--abc--1/rlog.zst'],
        only_union_types=True,
      )

  def test_segment_maneuvers_lateral_predicate(self):
    msgs = [
      _FakeMsg('carState'),  # before any active maneuver -> ignored
      _FakeMsg('alertDebug', 'Maneuver Active', 'step right 20mph'),
      _FakeMsg('carState'),
      _FakeMsg('alertDebug', 'Complete', 'step right 20mph'),
      _FakeMsg('alertDebug', 'Waiting', 'step right 20mph'),
      _FakeMsg('carState'),  # inactive gap -> ignored
      _FakeMsg('alertDebug', 'Active', 'step right 20mph'),
      _FakeMsg('carControl'),
      _FakeMsg('alertDebug', 'Waiting', 'step left 20mph'),
      _FakeMsg('alertDebug', 'Active', 'step left 20mph'),
      _FakeMsg('carState'),
    ]
    maneuvers = maneuver_report.segment_maneuvers(msgs, lambda text: 'Active' in text or text == 'Complete')
    self.assertEqual(len(maneuvers), 2)
    self.assertEqual(maneuvers[0][0], 'step right 20mph')
    self.assertEqual(len(maneuvers[0][1]), 2)
    self.assertEqual(len(maneuvers[0][1][0]), 3)  # Active alertDebug + carState + Complete alertDebug
    self.assertEqual(len(maneuvers[0][1][1]), 2)  # Active alertDebug + carControl
    self.assertEqual(maneuvers[1][0], 'step left 20mph')
    self.assertEqual(len(maneuvers[1][1]), 1)
    self.assertEqual(len(maneuvers[1][1][0]), 2)

  def test_segment_maneuvers_longitudinal_predicate(self):
    msgs = [
      _FakeMsg('alertDebug', 'Active', 'ignored by longitudinal'),
      _FakeMsg('carState'),
      _FakeMsg('alertDebug', 'Maneuver Active', 'gas step +1'),
      _FakeMsg('carState'),
      _FakeMsg('alertDebug', 'Complete', 'gas step +1'),  # ends run for longitudinal
      _FakeMsg('carState'),
      _FakeMsg('alertDebug', 'Maneuver Active', 'gas step +1'),
      _FakeMsg('carControl'),
    ]
    maneuvers = maneuver_report.segment_maneuvers(msgs, lambda text: 'Maneuver Active' in text)
    self.assertEqual(len(maneuvers), 1)
    self.assertEqual(maneuvers[0][0], 'gas step +1')
    self.assertEqual(len(maneuvers[0][1]), 2)
    self.assertEqual(len(maneuvers[0][1][0]), 2)
    self.assertEqual(len(maneuvers[0][1][1]), 2)

  def test_build_report_header(self):
    cp = _FakeCarParams({'carFingerprint': 'TEST_CAR', 'oldDEPRECATED': 1})
    init_data = types.SimpleNamespace(gitCommit='deadbeef', gitBranch='master', gitRemote='origin')

    header_no_desc = maneuver_report.build_report_header('Lateral maneuver report', 'TEST_CAR', 'a/b', None, cp, init_data)
    self.assertEqual(header_no_desc[1], '<h1>Lateral maneuver report</h1>\n')
    self.assertEqual(header_no_desc[-1], maneuver_report.SUMMARY_PLACEHOLDER)
    joined = ''.join(header_no_desc)
    self.assertFalse('Description:' in joined)
    self.assertTrue('deadbeef, master, origin' in joined)
    self.assertTrue("'carFingerprint': 'TEST_CAR'" in joined)
    self.assertFalse('oldDEPRECATED' in joined)

    header_with_desc = maneuver_report.build_report_header('Longitudinal maneuver report', 'TEST_CAR', 'a/b', 'tuning run', cp, init_data)
    self.assertTrue('<h3>Description: tuning run</h3>\n' in header_with_desc)

  def test_format_run_header(self):
    valid_html = maneuver_report.format_run_header(0, True)
    self.assertEqual(valid_html, "<details open><summary><h3 style='display: inline-block;'>Run #1</h3></summary>\n")

    invalid_html = maneuver_report.format_run_header(2, False)
    self.assertEqual(
      invalid_html,
      "<details ><summary><h3 style='display: inline-block;'>Run #3 <span style=\"color: red\">(invalid maneuver!)</span></h3></summary>\n",
    )

  def test_figure_to_webp_html(self):
    fig, ax = plt.subplots()
    ax.plot([0, 1], [0, 1])
    fignum = fig.number

    img_html = maneuver_report.figure_to_webp_html(fig)
    self.assertFalse(plt.fignum_exists(fignum))
    prefix = "<img src='data:image/webp;base64,"
    self.assertTrue(img_html.startswith(prefix))
    self.assertTrue(img_html.endswith("' style='width:100%; max-width:800px;'>\n"))

    b64_payload = img_html[len(prefix):img_html.index("' style=")]
    decoded = base64.b64decode(b64_payload)
    self.assertEqual(decoded[:4], b'RIFF')
    self.assertEqual(decoded[8:12], b'WEBP')

  def test_format_cross_time_stats(self):
    self.assertEqual(maneuver_report.format_cross_time_stats([]), [])
    self.assertEqual(maneuver_report.format_cross_time_stats([0.123, 0.456, 0.789]), [0.46, 0.12, 0.79])

  def test_insert_summary_table_and_write_report(self):
    cp = _FakeCarParams({'carFingerprint': 'TEST_CAR'})
    init_data = types.SimpleNamespace(gitCommit='abc', gitBranch='main', gitRemote='origin')
    builder = maneuver_report.build_report_header('Test report', 'TEST_CAR', 'dongle/route', None, cp, init_data)
    builder.append('<div>body</div>\n')

    maneuver_report.insert_summary_table(builder, [['step right', 2, 0.35, 0.3, 0.4]], ['maneuver', 'crossed', 'mean', 'min', 'max'])
    self.assertFalse(maneuver_report.SUMMARY_PLACEHOLDER in builder)
    html = ''.join(builder)
    self.assertTrue('<h2>Summary</h2>\n' in html)
    self.assertTrue('step right' in html)
    self.assertTrue(html.index('<h2>Summary</h2>') < html.index('<div>body</div>'))

    with tempfile.TemporaryDirectory() as tmpdir, mock.patch.object(maneuver_report.webbrowser, 'open_new_tab') as mock_open:
      out_dir = Path(tmpdir) / 'reports'
      out_fn = maneuver_report.write_report(out_dir, 'TEST_CAR', 'dongle/route', builder)
      self.assertEqual(out_fn, out_dir / 'TEST_CAR_dongle_route.html')
      self.assertTrue(out_fn.exists())
      self.assertEqual(out_fn.read_text(), html)
      mock_open.assert_called_once_with(str(out_fn))


if __name__ == '__main__':
  unittest.main()
