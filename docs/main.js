/* 自动配口型 · 网页版 Phase 0
 * 目标：验证浏览器能否稳定地把画面编码成绿幕 MP4。
 * 渲染用 Canvas 2D，编码用 WebCodecs，封装用 mp4-muxer。
 */
'use strict';

const el = (id) => document.getElementById(id);
const logBox = el('log');
let lastBlob = null;
let lastUrl = null;

function log(msg, cls) {
  const line = document.createElement('div');
  if (cls) line.className = cls;
  line.textContent = msg;
  logBox.appendChild(line);
  logBox.scrollTop = logBox.scrollHeight;
  // 同时打到控制台，方便自动化检查
  console.log('[phase0]', msg);
}

function clearLog() { logBox.innerHTML = ''; }

/* 任何脚本错误都显示到日志里，手机端出问题不用猜 */
window.addEventListener('error', (e) => {
  log(`脚本错误：${e.message || e.error || '未知'}（${e.filename || ''}:${e.lineno || 0}）`, 'err');
});
window.addEventListener('unhandledrejection', (e) => {
  log(`未处理的异常：${e.reason && e.reason.message ? e.reason.message : e.reason}`, 'err');
});

/* 启动自检：这行出现说明脚本确实跑起来了 */
document.addEventListener('DOMContentLoaded', () => {
  const ua = navigator.userAgent;
  const isMobile = /Android|iPhone|iPad|Mobile/i.test(ua);
  log(`脚本已加载 · ${isMobile ? '手机' : '电脑'} · ${ua.slice(0, 90)}`);
  log(`安全上下文：${window.isSecureContext ? '是' : '否（需 https:// 或 localhost）'}`,
      window.isSecureContext ? '' : 'err');
  log(`VideoEncoder：${typeof VideoEncoder !== 'undefined' ? '可用' : '不可用'}`,
      typeof VideoEncoder !== 'undefined' ? '' : 'err');
  log('点「开始编码测试」即可开始。');
});

/* ---------------- 图片选择 ---------------- */

const state = { char: null, mouth: null };   // { bitmap, name }

function bindFile(inputId, labelId, key) {
  const input = el(inputId);
  const label = el(labelId);
  input.addEventListener('change', async () => {
    const f = input.files && input.files[0];
    if (!f) return;
    try {
      const bmp = await createImageBitmap(f);
      state[key] = { bitmap: bmp, name: f.name };
      label.classList.add('filled');
      label.querySelector('span').textContent = `${f.name}（${bmp.width}×${bmp.height}）`;
      let img = label.querySelector('img');
      if (!img) {
        img = document.createElement('img');
        img.className = 'thumb';
        label.prepend(img);
      }
      img.src = URL.createObjectURL(f);
      log(`已载入${key === 'char' ? '立绘' : '嘴图'}：${f.name} ${bmp.width}×${bmp.height}`);
    } catch (e) {
      log(`读取图片失败：${e.message}`, 'err');
    }
  });
}
bindFile('fileChar', 'lblChar', 'char');
bindFile('fileMouth', 'lblMouth', 'mouth');

/* ---------------- 编码器探测 ---------------- */

async function pickCodec(width, height, bitrate, framerate) {
  if (typeof VideoEncoder === 'undefined') return null;
  // 从高到低试，H.264 最后兜底
  const candidates = [
    'avc1.640034', // High 5.2
    'avc1.640033', // High 5.1
    'avc1.640032', // High 5.0
    'avc1.640028', // High 4.0
    'avc1.4d0028', // Main 4.0
    'avc1.42001f', // Baseline 3.1
    'avc1.42E01E', // Baseline 3.0
  ];
  for (const codec of candidates) {
    try {
      const cfg = { codec, width, height, bitrate, framerate, avc: { format: 'avc' } };
      const r = await VideoEncoder.isConfigSupported(cfg);
      if (r && r.supported) {
        return { codec, config: cfg };
      }
    } catch (_) { /* 继续试下一个 */ }
  }
  return null;
}

/* ---------------- 主流程 ---------------- */

async function runTest() {
  clearLog();
  const [wStr, hStr] = el('size').value.split('x');
  const W = parseInt(wStr, 10);
  const H = parseInt(hStr, 10);
  const dur = Math.max(1, Math.min(30, parseFloat(el('dur').value) || 3));
  const fps = Math.max(12, Math.min(60, parseInt(el('fps').value, 10) || 30));
  const frames = Math.round(dur * fps);

  log(`目标：${W}×${H}，${dur} 秒 × ${fps}fps = ${frames} 帧`);
  // 诊断：WebCodecs 只在「安全上下文」里开放（HTTPS 或 localhost）
  log(`页面地址：${location.href}`);
  log(`安全上下文：${window.isSecureContext ? '是' : '否 —— 必须用 https:// 或 localhost 打开'}`,
      window.isSecureContext ? '' : 'err');
  const ua = navigator.userAgent;
  const m = ua.match(/Chrome\/(\d+)/);
  log(`浏览器：Chrome ${m ? m[1] : '?'} / ${navigator.platform || ''}`);

  const hasVC = typeof VideoEncoder !== 'undefined';
  log(`VideoEncoder 可用：${hasVC ? '是' : '否'}` +
      (hasVC ? '' : (window.isSecureContext
        ? '（浏览器内核不支持 WebCodecs，建议 Chrome 94+ / Edge 94+）'
        : '（当前不是安全上下文，请改用 https:// 地址）')),
      hasVC ? 'ok' : 'err');
  if (!hasVC) return;

  const bitrate = Math.round(W * H * fps * 0.12);   // 经验值
  const picked = await pickCodec(W, H, bitrate, fps);
  if (!picked) {
    log('没有可用的 H.264 编码配置，无法继续。', 'err');
    return;
  }
  log(`编码器：${picked.codec}（${(bitrate / 1e6).toFixed(1)} Mbps）`, 'ok');

  // 画布与合成
  const canvas = document.createElement('canvas');
  canvas.width = W; canvas.height = H;
  const ctx = canvas.getContext('2d', { alpha: false });

  // 封装器
  const target = new Mp4Muxer.ArrayBufferTarget();
  const muxer = new Mp4Muxer.Muxer({
    target,
    video: { codec: 'avc', width: W, height: H },
    fastStart: 'in-memory',
  });

  let encodeError = null;
  const encoder = new VideoEncoder({
    output: (chunk, meta) => {
      try { muxer.addVideoChunk(chunk, meta); }
      catch (e) { encodeError = e; }
    },
    error: (e) => { encodeError = e; },
  });
  encoder.configure(picked.config);

  // 立绘布局：按高度铺满 80%
  const layout = computeLayout(state.char, W, H);

  const t0 = performance.now();
  for (let i = 0; i < frames; i++) {
    drawFrame(ctx, W, H, i / fps, frames, layout);
    const frame = new VideoFrame(canvas, {
      timestamp: Math.round((i / fps) * 1e6),
      duration: Math.round(1e6 / fps),
    });
    encoder.encode(frame, { keyFrame: i % Math.max(1, fps) === 0 });
    frame.close();
    if (encodeError) break;
    // 每 10 帧让出主线程，避免手机端界面卡死
    if (i % 10 === 9) await new Promise(r => setTimeout(r, 0));
    if (i % 15 === 0) log(`  编码 ${i}/${frames} 帧…`);
  }

  await encoder.flush();
  encoder.close();
  if (encodeError) {
    log(`编码失败：${encodeError.message || encodeError}`, 'err');
    return;
  }
  muxer.finalize();
  const tEncode = performance.now() - t0;

  const buffer = target.buffer;
  const mb = buffer.byteLength / 1024 / 1024;
  log(`编码完成：${frames} 帧，用时 ${(tEncode / 1000).toFixed(2)} 秒`, 'ok');
  log(`速度：${(frames / (tEncode / 1000)).toFixed(1)} fps（${
      (frames / (tEncode / 1000) / fps * 100).toFixed(0)}% 实时）`);
  log(`文件大小：${mb.toFixed(2)} MB（${(mb / dur * 8).toFixed(1)} Mbps）`);

  lastBlob = new Blob([buffer], { type: 'video/mp4' });
  const url = URL.createObjectURL(lastBlob);
  if (lastUrl) URL.revokeObjectURL(lastUrl);
  lastUrl = url;
  const video = el('preview');
  video.src = url;
  video.style.display = 'block';
  el('btnDown').disabled = false;

  log('已生成 MP4（绿幕背景），可点「下载 MP4」保存。', 'ok');
  return { frames, ms: Math.round(tEncode), bytes: buffer.byteLength, codec: picked.codec };
}

/* ---------------- 绘制 ---------------- */

function computeLayout(char, W, H) {
  if (!char) {
    return { w: W * 0.5, h: H * 0.5, x: W * 0.25, y: H * 0.25 };
  }
  const bmp = char.bitmap;
  // 高度占画布 78%，宽度按比例，超出则按宽度收
  let h = H * 0.78;
  let w = h * (bmp.width / bmp.height);
  if (w > W * 0.9) { w = W * 0.9; h = w * (bmp.height / bmp.width); }
  return { w, h, x: (W - w) / 2, y: H - h };   // 底对齐
}

function drawFrame(ctx, W, H, t, frames, layout) {
  // 绿幕底
  ctx.fillStyle = '#00ff00';
  ctx.fillRect(0, 0, W, H);

  // 立绘
  if (state.char) {
    const b = state.char.bitmap;
    ctx.drawImage(b, layout.x, layout.y, layout.w, layout.h);

    // 嘴：贴在脸的固定相对位置，随节奏开合（仅用于验证渲染链路）
    if (state.mouth) {
      const m = state.mouth.bitmap;
      const cx = layout.x + layout.w * 0.5;
      const cy = layout.y + layout.h * 0.34;
      const open = 0.35 + 0.65 * Math.abs(Math.sin(t * Math.PI * 2 * 1.6));
      const mw = layout.w * 0.16;
      const mh = mw * (m.height / m.width) * open;
      ctx.drawImage(m, cx - mw / 2, cy - mh / 2, mw, mh);
    }
  } else {
    // 没有素材时画一个跳动的方块，验证编码本身
    const s = Math.min(W, H) * 0.18;
    const y = H * 0.5 + Math.sin(t * Math.PI * 2) * H * 0.15;
    ctx.fillStyle = '#ffffff';
    ctx.fillRect(W / 2 - s / 2, y - s / 2, s, s);
  }

  // 左上角帧号（验证时间对齐）
  ctx.fillStyle = '#000000';
  ctx.font = `bold ${Math.round(H / 40)}px monospace`;
  ctx.fillText(`F${String(Math.round(t * 30)).padStart(4, '0')}`, W * 0.02, H * 0.045);
}

/* ---------------- 事件 ---------------- */

el('btnRun').addEventListener('click', async () => {
  const btn = el('btnRun');
  btn.disabled = true;
  const oldText = btn.textContent;
  btn.textContent = '编码中…';
  // 手机上按钮在页面顶部，日志在下面：先滚过去，免得以为没反应
  try { logBox.scrollIntoView({ behavior: 'smooth', block: 'center' }); } catch (_) {}
  log('已点击，开始执行…');
  try { await runTest(); }
  catch (e) { log(`出错：${e.message || e}`, 'err'); console.error(e); }
  finally { btn.disabled = false; btn.textContent = oldText; }
});

el('btnDown').addEventListener('click', () => {
  if (!lastBlob) return;
  const a = document.createElement('a');
  a.href = lastUrl;
  a.download = `lipsync_web_test_${Date.now()}.mp4`;
  a.click();
});

// 供自动化测试调用
window.__phase0 = { runTest, state, getBlob: () => lastBlob };

/* ---------------- 自动测试模式（?auto=1，供无头浏览器/CI 用） ---------------- */
if (new URLSearchParams(location.search).get('auto') === '1') {
  window.addEventListener('load', async () => {
    const out = document.createElement('div');
    out.id = 'auto-result';
    document.body.appendChild(out);
    try {
      const r = await runTest();
      out.textContent = 'RESULT ' + JSON.stringify(r);
      document.title = 'RESULT ' + JSON.stringify(r);
    } catch (e) {
      out.textContent = 'ERROR ' + (e && e.message ? e.message : e);
      document.title = 'ERROR';
    }
  });
}
