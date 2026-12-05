"""可选的 GPU 渲染路径：OpenGL（moderngl）逐帧合成 + 显卡硬编（NVENC/QSV/AMF）。

- 合成方案（每帧画哪些图、在什么位置/尺寸）与 CPU 路径共用 renderer.plan_frame，
  保证两条管线画面一致；
- 素材以纹理形式上显卡（只传一次），每帧只画 2~4 个四边形，几乎零 CPU 开销；
- 编码优先探测 h264_nvenc → h264_qsv → h264_amf，都没有则退回 libx264；
- 任何一步失败（没装 moderngl / 无 OpenGL 3.3+ / 硬编不可用）都会抛异常，
  由 renderer.render() 捕获并回退到 CPU 管线。

安装::

    pip install moderngl
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from PIL import Image

from .renderer import (Assets, _blink_windows, _heat_state, get_ffmpeg_exe,
                       plan_frame, subprocess_quiet_kwargs)
from .timeline import Timeline

_VERT = """
#version 330
in vec2 in_pos;      // 四边形角点：-0.5 ~ 0.5
in vec2 in_uv;
uniform vec2 u_center;   // NDC 中心
uniform vec2 u_size;     // NDC 尺寸
uniform float u_flip;    // 1.0 = 纹理坐标水平镜像（陀螺转到背面时用）
out vec2 v_uv;
void main() {
    // 不改 UV 数据、不翻转素材图：在 shader 里按需镜像
    v_uv = vec2(mix(in_uv.x, 1.0 - in_uv.x, u_flip), in_uv.y);
    gl_Position = vec4(u_center + in_pos * u_size, 0.0, 1.0);
}
"""

_FRAG = """
#version 330
uniform sampler2D u_tex;
uniform vec4 u_tint;     // rgb = 染色目标色，a = 强度 0~1（红温用）
in vec2 v_uv;
out vec4 f_color;
void main() {
    vec4 c = texture(u_tex, v_uv);
    // 只改 RGB、不动 alpha：透明区域不会把颜色染到背景上
    c.rgb = mix(c.rgb, u_tint.rgb, u_tint.a);
    f_color = c;
}
"""


class GpuComposer:
    """OpenGL 离屏合成器：纹理缓存 + 每帧画图层四边形。"""

    def __init__(self, width: int, height: int):
        import moderngl  # 延迟导入，未安装时不影响 CPU 路径

        self.mgl = moderngl
        self.ctx = moderngl.create_context(standalone=True)
        self.W, self.H = width, height

        self.prog = self.ctx.program(vertex_shader=_VERT, fragment_shader=_FRAG)
        # 单位四边形（中心原点）：pos + uv
        quad = [
            # x, y, u, v
            -0.5, -0.5, 0.0, 0.0,
             0.5, -0.5, 1.0, 0.0,
             0.5,  0.5, 1.0, 1.0,
            -0.5,  0.5, 0.0, 1.0,
        ]
        import array
        vbo = self.ctx.buffer(array.array("f", quad).tobytes())
        self.vao = self.ctx.vertex_array(
            self.prog, [(vbo, "2f 2f", "in_pos", "in_uv")])
        self.ctx.enable(self.mgl.BLEND)
        self.ctx.blend_func = (
            self.mgl.SRC_ALPHA, self.mgl.ONE_MINUS_SRC_ALPHA)

        self.target = self.ctx.texture((width, height), 4)
        self.fbo = self.ctx.framebuffer(color_attachments=[self.target])
        self._tex_cache: dict[str, object] = {}

    def _texture(self, key: str, img: Image.Image):
        tex = self._tex_cache.get(key)
        if tex is None:
            # OpenGL 纹理原点在左下角，上下翻转上传
            data = img.transpose(Image.FLIP_TOP_BOTTOM).tobytes()
            tex = self.ctx.texture(img.size, 4, data)
            # mipmap + 三线性过滤：大幅压缩（如陀螺转到纸片厚度）时接近 LANCZOS，
            # 避免与 CPU 路径出现肉眼可见的锯齿差
            tex.build_mipmaps()
            tex.filter = (self.mgl.LINEAR_MIPMAP_LINEAR, self.mgl.LINEAR)
            self._tex_cache[key] = tex
        return tex

    def draw(self, bg, sprites, tint: tuple[float, float, float, float] | None = None) -> bytes:
        """按合成方案画一帧，返回 RGBA 字节（已翻转为顶向下）。

        tint=(r, g, b, k)：红温染色，r/g/b 为 0~1，k 为 0~1 强度。
        """
        self.fbo.use()
        if bg:
            self.ctx.clear(bg[0] / 255, bg[1] / 255, bg[2] / 255, bg[3] / 255)
        else:
            self.ctx.clear(0.0, 0.0, 0.0, 0.0)
        t = tint or (1.0, 0.18, 0.12, 0.0)
        self.prog["u_tint"] = (t[0], t[1], t[2], t[3])
        W2, H2 = self.W, self.H
        for key, img, px, py, w, h, flip in sprites:
            tex = self._texture(key, img)
            tex.use(0)
            # 像素坐标（顶向下）→ NDC（底向上）
            self.prog["u_center"] = (px / W2 * 2 - 1, -(py / H2 * 2 - 1))
            self.prog["u_size"] = (w / W2 * 2, h / H2 * 2)
            self.prog["u_flip"] = 1.0 if flip else 0.0
            self.vao.render(self.mgl.TRIANGLE_FAN)
        return self.fbo.read(components=4)

    def release(self):
        try:
            self.fbo.release()
            self.target.release()
            for tex in self._tex_cache.values():
                tex.release()
        except Exception:
            pass


def pick_gpu_encoder(exe: str) -> str | None:
    """探测可用的显卡 H.264 硬编：N 卡 → Intel 核显 → A 卡。"""
    try:
        out = subprocess.run(
            [exe, "-hide_banner", "-encoders"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            **subprocess_quiet_kwargs(),
        ).stdout
    except Exception:
        return None
    for enc in ("h264_nvenc", "h264_qsv", "h264_amf"):
        if enc in out:
            return enc
    return None


def render_gpu(
    cfg: dict,
    timeline: Timeline,
    output_path: str | Path,
    duration: float,
    audio_path: str | Path | None = None,
    progress_cb=None,
    cancel_cb=None,
) -> None:
    """GPU 合成 + 显卡硬编渲染 MP4。失败抛异常，由调用方回退 CPU。"""
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    # 开渲前检查输出盘剩余空间
    from .renderer import check_disk_space, estimate_output_bytes
    _need = estimate_output_bytes(cfg, duration, output_path.suffix, "prores")
    _warn = check_disk_space(output_path, _need)
    if _warn:
        raise RuntimeError(_warn)

    W = cfg["canvas"]["width"]
    H = cfg["canvas"]["height"]
    fps = cfg["fps"]

    composer = GpuComposer(W, H)
    try:
        assets = Assets(cfg)
        blinks = _blink_windows(cfg, duration)
        total_frames = max(1, int(round(duration * fps)))
        exe = get_ffmpeg_exe()

        encoder = pick_gpu_encoder(exe) or "libx264"
        # 透明背景在 mp4 里压黑底
        flatten = None
        if not cfg["canvas"].get("background"):
            flatten = (0, 0, 0, 255)

        cmd = [
            exe, "-y",
            "-nostats", "-loglevel", "error",
            "-f", "rawvideo", "-pix_fmt", "rgba",
            "-s", f"{W}x{H}", "-framerate", str(fps),
            "-i", "pipe:0",
        ]
        if audio_path:
            cmd += ["-i", str(audio_path)]
        cmd += ["-c:v", encoder]
        if encoder == "libx264":
            cmd += ["-preset", "veryfast", "-crf", "20"]
        cmd += [
            "-pix_fmt", "yuv420p",
            "-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2",
            "-r", str(fps),
        ]
        if audio_path:
            cmd += ["-c:a", "aac", "-b:a", "192k"]
        # 不加 -shortest：音频比视频短时 ffmpeg 会提前退出（Broken pipe）并吃掉结尾留白
        cmd += [str(output_path)]

        proc = subprocess.Popen(
            cmd, stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            **subprocess_quiet_kwargs(),
        )
        print(f"[GPU] OpenGL 合成 + 编码器 {encoder}")
        rc = 1
        try:
            for i in range(total_frames):
                t_now = i / fps
                bg, sprites = plan_frame(assets, cfg, timeline, t_now, blinks)
                # 用预缩放后的小图上传纹理：省显存，也避免每帧从原图采样
                sprites = [(k, assets._prepared(img), px, py, w, h, fl)
                           for k, img, px, py, w, h, fl in sprites]
                # 红温染色：强度交给 shader，RGB 与 CPU 端保持一致
                _, heat_k = _heat_state(cfg, timeline, t_now)
                tint = None
                if heat_k > 0.002:
                    hc = tuple((cfg["character"].get("heat") or {}).get("color")
                               or (255, 48, 32))
                    tint = (hc[0] / 255.0, hc[1] / 255.0, hc[2] / 255.0, heat_k)
                data = composer.draw(bg, sprites, tint)
                # fbo.read 读出的是底向上图像，翻转为顶向下（纯内存拷贝，开销可忽略）
                img = Image.frombytes("RGBA", (W, H), data).transpose(
                    Image.FLIP_TOP_BOTTOM)
                if flatten:
                    base = Image.new("RGBA", (W, H), flatten)
                    base.alpha_composite(img)
                    img = base
                try:
                    proc.stdin.write(img.tobytes())
                except BrokenPipeError:
                    break
                if progress_cb:
                    progress_cb(i + 1, total_frames)
                if (i + 1) % 30 == 0 or i + 1 == total_frames:
                    print(f"  渲染帧 {i + 1}/{total_frames} (GPU)")
                if cancel_cb and cancel_cb():
                    proc.kill()
                    raise RuntimeError("用户取消了渲染。")
            proc.stdin.close()
            err = proc.stderr.read()
            rc = proc.wait()
        except BaseException:
            try:
                proc.kill()
            except Exception:
                pass
            raise

        if rc != 0:
            raise RuntimeError(f"ffmpeg({encoder}) 编码失败:\n{err[-2000:]}")
        print(f"[完成] 视频已导出: {output_path}"
              f"（{total_frames} 帧，{duration:.2f} 秒，GPU 管线）")
    finally:
        composer.release()
