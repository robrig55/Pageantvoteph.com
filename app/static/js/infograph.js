/* Infographs (render iframe): photo zoom/position, and the Video option's moving background + MP4 maker.
 * Ported 2026-12-19 from Vantle's infograph/motion.js.
 * igPhotos(zoom, shift)  crops every [data-face="scale focusX focusY mode"] box; resolves when done. A photo always fills its box.
 * igMotion.start(look)   paints the moving background behind a see-through board. look: {kind:'a'|'b'} for the
 *                        Top 10/5 A/B designs, {kind:'picture', src, bg, art} for the designs on a background picture.
 * igMotion.mp4(progress) one transparent picture of the board over each background frame, encoded in the browser
 *                        (WebCodecs H.264 + mp4-muxer). Everything moves in whole cycles, so the video loops smoothly. */
(function () {
  var W = 1080, H = 1350, LENGTH = 8, FPS = 30, TAU = Math.PI * 2, look = null, picture = null, ready = Promise.resolve();

  function load(src) {
    return new Promise(function (ok, no) { var i = new Image(); i.onload = function () { ok(i); }; i.onerror = no; i.src = src; });
  }

  // ---------------------------------------------------------------- photos
  window.igPhotos = function (zoom, shift) {
    return Promise.all([].map.call(document.querySelectorAll('[data-face]'), function (el) {
      var v = el.dataset.face.split(' '), url = /url\(["']?(.*?)["']?\)/.exec(el.style.backgroundImage);
      if (!url) return null;
      return load(url[1]).then(function (img) {
        var w = el.clientWidth, h = el.clientHeight, cover = Math.max(w / img.naturalWidth, h / img.naturalHeight);
        // mode 'h': scale is in % of the box height; mode 'c': times the size that just covers the box.
        var base = v[3] === 'h' ? h * v[0] / 100 / img.naturalHeight : cover * v[0];
        // A photo that exactly fits its box can't move, so moving it also enlarges it a little.
        var s = Math.max(base * zoom / 100, cover * (1 + Math.abs(shift) / 200));
        el.style.backgroundSize = (img.naturalWidth * s).toFixed(2) + 'px ' + (img.naturalHeight * s).toFixed(2) + 'px';
        el.style.backgroundPosition = v[1] + '% ' + Math.max(0, Math.min(100, +v[2] + shift)) + '%';
      }, function () {});                                              // a missing photo must not block the download
    }));
  };

  // ------------------------------------------------------------ background
  var seed = 7, dots = [];                                             // fixed pseudo-random: preview and video match
  function rnd() { seed = (seed * 16807) % 2147483647; return seed / 2147483647; }
  for (var i = 0; i < 70; i++) {
    dots.push({ x: rnd() * W, y: rnd(), r: 2 + rnd() * rnd() * 20, up: 1 + (rnd() * 2 | 0), sway: 12 + rnd() * 36,
      phase: rnd() * TAU, blink: 1 + (rnd() * 3 | 0), c: i % 3 });
  }
  var GOLD = ['234,214,162', '221,189,110', '255,255,255'], WHITE = ['255,255,255', '255,255,255', '255,255,255'];
  function dark(a, b, c, lights) { return { screen: true, blobs: [[a, .34], [b, .34], [c, .28]], dots: lights || GOLD, dot: .42, sweep: .1 }; }
  function light(a, b, c, lights) { return { blobs: [[a, .34], [b, .34], [c, .4]], dots: lights || WHITE, dot: .6, sweep: .4 }; }
  var LOOKS = {
    a: { base: ['#0c0b0a', '#1a1409'], blobs: [['207,166,74', .26], ['149,112,40', .3], ['184,141,52', .24]], dots: GOLD, dot: .32, sweep: .07 },
    b: { base: ['#fffdf6', '#f6edd6'], blobs: [['221,189,110', .3], ['207,166,74', .22], ['255,255,255', .7]], dots: ['184,141,52', '207,166,74', '149,112,40'], dot: .2, sweep: .6 },
    1: dark('207,166,74', '150,150,165', '149,112,40'),
    2: dark('214,90,170', '90,90,230', '207,166,74'),
    3: dark('190,170,60', '0,130,230', '40,70,220'),
    4: dark('40,200,60', '150,200,70', '20,140,60'),
    5: light('255,150,190', '255,190,120', '255,255,255'),
    6: light('120,225,255', '225,250,170', '255,255,255', ['255,255,255', '90,190,220', '255,255,255']),
    7: light('150,200,255', '240,170,245', '255,255,255'),
    8: dark('230,40,30', '190,20,20', '255,120,60', ['255,120,90', '234,214,162', '255,255,255']),
    9: light('175,180,225', '205,205,220', '255,255,255', ['150,155,200', '190,190,205', '255,255,255']),
    10: light('255,240,90', '245,110,20', '255,220,120')
  };
  var PATHS = [[.2, .3, .3, .2, 1, 1, 0], [.82, .62, .26, .26, 1, 1, 2.1], [.5, .95, .36, .16, 1, 2, 4.2]];

  function blob(ctx, x, y, r, rgb, a) {
    var g = ctx.createRadialGradient(x, y, 0, x, y, r);
    g.addColorStop(0, 'rgba(' + rgb + ',' + a + ')'); g.addColorStop(.5, 'rgba(' + rgb + ',' + a * .42 + ')'); g.addColorStop(1, 'rgba(' + rgb + ',0)');
    ctx.fillStyle = g; ctx.fillRect(x - r, y - r, 2 * r, 2 * r);
  }
  function draw(ctx, t) {
    var L = LOOKS[look.kind === 'picture' ? look.bg : look.kind], k = t / LENGTH, w = TAU * k;
    ctx.globalCompositeOperation = 'source-over'; ctx.globalAlpha = 1;
    if (picture) {
      if (look.art) ctx.drawImage(picture, 0, 0, W, H);                // lettering and frames are part of the picture: it stays put
      else {
        var z = 1.1 + .04 * Math.sin(w), dx = 34 * Math.cos(w), dy = 30 * Math.sin(w);
        ctx.drawImage(picture, (W - W * z) / 2 + dx, (H - H * z) / 2 + dy, W * z, H * z);
      }
    } else {
      var bg = ctx.createLinearGradient(0, 0, W, H); bg.addColorStop(0, L.base[0]); bg.addColorStop(1, L.base[1]);
      ctx.fillStyle = bg; ctx.fillRect(0, 0, W, H);
    }
    if (L.screen) ctx.globalCompositeOperation = 'screen';
    PATHS.forEach(function (p, i) {
      blob(ctx, W * (p[0] + p[2] * Math.sin(w * p[4] + p[6])), H * (p[1] + p[3] * Math.cos(w * p[5] + p[6])), 640, L.blobs[i][0], L.blobs[i][1]);
    });
    ctx.save(); ctx.translate(-900 + k * (W + 1800), H / 2); ctx.rotate(.35);   // light sweep, off-screen at the seam
    var s = ctx.createLinearGradient(-230, 0, 230, 0);
    s.addColorStop(0, 'rgba(255,255,255,0)'); s.addColorStop(.5, 'rgba(255,255,255,' + L.sweep + ')'); s.addColorStop(1, 'rgba(255,255,255,0)');
    ctx.fillStyle = s; ctx.fillRect(-230, -1200, 460, 2400); ctx.restore();
    dots.forEach(function (d) {                                        // rising lights
      var y = 1 - ((d.y + k * d.up) % 1), edge = Math.min(1, y * 6, (1 - y) * 6);
      var a = L.dot * edge * (.35 + .65 * (.5 + .5 * Math.sin(w * d.blink + d.phase))) * (d.r > 10 ? .4 : 1);
      ctx.fillStyle = 'rgba(' + L.dots[d.c] + ',' + a + ')';
      ctx.beginPath(); ctx.arc(d.x + d.sway * Math.sin(w + d.phase), y * H, d.r, 0, TAU); ctx.fill();
    });
    if (picture && look.art && L.screen) {                             // gold lettering and frame pulse gently
      ctx.globalAlpha = .25 + .25 * Math.sin(w * 2); ctx.drawImage(picture, 0, 0, W, H);
    } else if (picture && look.art) {                                  // light pictures: keep the lettering crisp over the lights
      ctx.globalCompositeOperation = 'multiply'; ctx.globalAlpha = .45; ctx.drawImage(picture, 0, 0, W, H);
    }
    ctx.globalCompositeOperation = 'source-over'; ctx.globalAlpha = 1;
  }

  function start(chosen) {
    look = chosen;
    document.documentElement.classList.add('moving');
    var c = document.createElement('canvas'), ctx = c.getContext('2d');
    c.id = 'ig-motion'; c.width = W; c.height = H;
    document.body.insertBefore(c, document.getElementById('board'));
    ready = (look.src ? load(look.src) : Promise.resolve(null)).then(function (img) {
      picture = img;
      var t0 = performance.now();
      (function tick() { draw(ctx, ((performance.now() - t0) / 1000) % LENGTH); requestAnimationFrame(tick); })();
    });
    ready.catch(function () {});                                       // mp4() reports it
  }

  // ------------------------------------------------------------------- mp4
  async function config() {
    if (!window.VideoEncoder) throw new Error('unsupported');
    var codecs = ['avc1.640028', 'avc1.4d0028', 'avc1.420028'];        // High, Main, Baseline
    for (var i = 0; i < codecs.length; i++) {
      var c = { codec: codecs[i], width: W, height: H, bitrate: 8e6, framerate: FPS, avc: { format: 'avc' } };
      try { if ((await VideoEncoder.isConfigSupported(c)).supported) return c; } catch (e) { /* try the next one */ }
    }
    throw new Error('unsupported');
  }
  async function mp4(onProgress) {
    await ready;
    var conf = await config();
    var front = await html2canvas(document.getElementById('board'), { width: W, height: H, scale: 1, logging: false, useCORS: true, backgroundColor: null });
    var c = document.createElement('canvas'); c.width = W; c.height = H;
    var ctx = c.getContext('2d', { alpha: false }), failed = null, total = LENGTH * FPS;
    var muxer = new Mp4Muxer.Muxer({ target: new Mp4Muxer.ArrayBufferTarget(), fastStart: 'in-memory',
      video: { codec: 'avc', width: W, height: H, frameRate: FPS } });
    var enc = new VideoEncoder({ output: function (chunk, meta) { muxer.addVideoChunk(chunk, meta); }, error: function (e) { failed = e; } });
    try {
      enc.configure(conf);
      for (var n = 0; n < total; n++) {
        if (failed) throw failed;
        draw(ctx, n / FPS); ctx.drawImage(front, 0, 0);
        var frame = new VideoFrame(c, { timestamp: Math.round(n * 1e6 / FPS), duration: Math.round(1e6 / FPS) });
        enc.encode(frame, { keyFrame: n % (FPS * 2) === 0 }); frame.close();
        // Let the encoder catch up and the page repaint.
        do { await new Promise(function (r) { setTimeout(r, 0); }); } while (enc.encodeQueueSize > 8 && !failed);
        onProgress((n + 1) / total);
      }
      await enc.flush();
      if (failed) throw failed;
    } finally { if (enc.state !== 'closed') enc.close(); }
    muxer.finalize();
    return new Blob([muxer.target.buffer], { type: 'video/mp4' });
  }
  window.igMotion = { start: start, mp4: mp4 };
})();
