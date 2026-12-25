// Display recorded model outputs only. Never connect to the vehicle.
(() => {
  const ui = id => document.getElementById(id);
  const seek = ui('seek');
  const play = ui('play');
  const status = ui('replay-status');
  let points = [], source = '', frame = 0, index = 0, running = false;
  function phaseFor(accel) {
    if (accel < -0.3) return 'FRENA';
    if (accel > 0.3) return 'ACCELERA';
    return 'MANTIENI';
  }
  function setStatus(text, isError = false) {
    status.classList.toggle('error', isError);
    status.setAttribute('role', isError ? 'alert' : 'status');
    status.textContent = text;
  }
  function pause() {
    cancelAnimationFrame(frame);
    running = false;
    play.textContent = 'Riproduci';
  }
  function clearTrace() {
    pause();
    points = [];
    source = '';
    index = 0;
    seek.min = 0;
    seek.max = 0;
    seek.value = 0;
    play.disabled = seek.disabled = true;
    ui('clock').textContent = '';
    ui('trace-summary').textContent = '';
    window.setCommand({steer_deg: 0, accel: 0, phase: 'MANTIENI'});
  }
  function show() {
    if (!points.length) return;
    const t = Number(seek.value);
    while (index && points[index].t > t) index--;
    while (index + 1 < points.length && points[index+1].t <= t) index++;
    const p = points[index];
    window.setCommand({steer_deg: p.d.steer_deg, accel: p.d.accel, phase: phaseFor(p.d.accel)});
    const clock = ui('clock');
    const nextClock = t.toFixed(1) + ' / ' + Number(seek.max).toFixed(1) + ' s';
    if (clock.textContent !== nextClock) clock.textContent = nextClock;
  }
  function load(samples, label) {
    pause();
    if (samples.length < 2 || samples.some((p,i) => !Number.isFinite(p.t) || p.t < 0 ||
        (i && p.t < samples[i-1].t) || !Number.isFinite(p.d?.steer_deg) || !Number.isFinite(p.d?.accel))
        || samples.at(-1).t <= samples[0].t) throw new Error('Servono almeno due eventi cmd validi ordinati nel tempo.');
    points = samples;
    index = 0;
    source = label;
    seek.min = points[0].t;
    seek.max = points.at(-1).t;
    seek.value = seek.min;
    play.disabled = seek.disabled = false;
    setStatus(label + ' · ' + points.length + ' campioni', false);
    const peak = samples.reduce((max, point) => Math.max(max, Math.abs(point.d.steer_deg)), 0);
    const minAccel = samples.reduce((min, point) => Math.min(min, point.d.accel), Infinity);
    ui('trace-summary').textContent =
      `Picco sterzo ${peak.toFixed(1)}° · Accelerazione minima ${minAccel.toFixed(1)} m/s²`;
    show();
  }
  play.onclick = () => {
    if (running) return pause();
    if (!points.length) return;
    if (Number(seek.value) >= Number(seek.max)) seek.value = seek.min;
    const start = performance.now() - Number(seek.value) * 1000;
    running = true;
    play.textContent = 'Pausa';
    function tick(now) {
      seek.value = Math.min(Number(seek.max), (now-start)/1000);
      show();
      if (Number(seek.value) >= Number(seek.max)) pause();
      else frame = requestAnimationFrame(tick);
    }
    frame = requestAnimationFrame(tick);
  };
  seek.oninput = () => { pause(); show(); };
  ui('trace').onchange = async event => {
    const file = event.target.files[0];
    if (!file) return;
    pause();
    try {
      if (file.size > 16000000) throw new Error('Il limite è 16 MB.');
      const rows = (await file.text()).split(/\r?\n/).filter(s => s.trim()).map(s => JSON.parse(s));
      if (!ui('replay').disabled) load(rows.filter(r => r?.type === 'cmd'), 'Replay locale');
    } catch (e) {
      clearTrace();
      setStatus(e instanceof SyntaxError ? 'Formato JSONL non valido.' : e.message, true);
    } finally {
      event.target.value = '';
    }
  };
  const scenario = ui('scenario');
  const traces = {
    curve: t => ({
      steer_deg: 34 * Math.sin(Math.PI * t / 20) ** 2,
      accel: t < 10 ? -0.8 * Math.sin(Math.PI * t / 10) : 0.6 * Math.sin(Math.PI * (t - 10) / 10),
    }),
    braking: t => ({
      steer_deg: 0,
      accel: t >= 5 && t <= 12 ? -2.6 * Math.sin(Math.PI * (t - 5) / 7) : 0,
    }),
    straight: t => ({
      steer_deg: 1.4 * Math.sin(Math.PI * t / 5),
      accel: t < 5 ? Math.sin(Math.PI * t / 5) : 0,
    }),
  };
  function loadScenario() {
    ui('trace').value = '';
    const makePoint = traces[scenario.value];
    const label = scenario.selectedOptions[0].textContent;
    load(Array.from({ length: 201 }, (_, n) => ({
      t: n / 10, d: makePoint(n / 10),
    })), `Esempio sintetico · ${label}`);
  }
  scenario.onchange = loadScenario;
  ui('sample').onclick = loadScenario;
  window.restoreReplayHud = () => {
    if (points.length) show();
    else window.setCommand({steer_deg: 0, accel: 0, phase: 'MANTIENI'});
  };
  ui('start').addEventListener('click', () => {
    pause();
    ui('replay').disabled = true;
    window.setCommand({steer_deg:0,accel:0,phase:'Acquisizione · nessuna inferenza'});
  }, true);
  loadScenario();
})();
