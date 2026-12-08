"""内嵌时间轴面板：帧步进预览 + 音频同步 + 单帧口型覆盖 + 撤销 + 工程文件。

作为 ttk.Frame 常驻在主窗口右栏；素材就绪后由主窗口调用 load() 加载。
覆盖表常驻在面板里，主窗口渲染时通过 panel.overrides 取用。
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from PIL import Image, ImageTk

from lipsync.overrides import FrameOverride, OverrideTable
from lipsync.audio_player import AudioPlayer, SilentClock, load_audio_pcm
from lipsync.renderer import Assets, compose_frame, _blink_windows
from lipsync.timeline import Timeline

PREVIEW_MAX_W = 960
PREVIEW_MAX_H = 760
UNDO_LIMIT = 100

SHAPES = ["A", "I", "U", "E", "O", "closed"]
SHAPE_LABEL = {"closed": "闭嘴"}

# 演示模式口型循环脚本（模拟一段"说话"，含停顿，方便看弹跳触发）
DEMO_SEQ = ["closed", "A", "I", "U", "E", "O", "A", "E",
            "closed", "closed", "O", "U", "I", "A", "closed"]
DEMO_STEP = 0.42


def _fmt_tc(t: float) -> str:
    m = int(t // 60)
    return f"{m:02d}:{t - m * 60:06.3f}"


class TimelinePanel(ttk.Frame):
    """常驻时间轴编辑面板。

    生命周期：
    - 构造时只有骨架（占位提示）；
    - load(cfg, syllables, timeline, duration, pcm) 就绪后可交互；
    - 参数变化时主窗口调用 reload，保留覆盖表与播放位置。
    """

    def __init__(self, master, app):
        super().__init__(master)
        self.app = app
        self.cfg = None
        self.syllables = []
        self.base_timeline = None
        self.effective = None
        self.duration = 0.0
        self.fps = 30

        self.overrides = OverrideTable()
        self.undo_stack: list[tuple] = []
        self.redo_stack: list[tuple] = []
        self.t = 0.0
        self.playing = False
        self.player = SilentClock(0.0)
        self.assets = None
        self.pcfg = None
        self.blinks = []
        self._photo = None
        self._after_id = None

        # 演示模式（无乐谱时）：口型循环 + 定格
        self.demo_mode = False
        self.demo_hold = None
        self.demo_timeline = None
        self.demo_dur = 0.0
        self._demo_hold_tl = None

        # 双关键帧：当前拖柄姿态 [dx, dy, sx, sy]（全尺寸画布坐标系）
        self.kf_pose = [0.0, 0.0, 1.0, 1.0]
        self._kf_drag = None
        self._mouth_pick = False       # 拖动嘴巴模式
        self._mouth_drag = False
        self._mouth_sync_id = None     # 滚轮缩放后延迟同步到界面参数
        self._mouth_rot_drag = None    # 右键拖旋转：(起始x, 起始角度)
        self._mouth_rect = None        # 当前帧嘴巴包围盒 (cx, cy, w, h)
        self._mouth_selected = False   # 是否选中嘴巴（显示变换框）
        self._mouth_op = None          # 当前变换操作
        self._char_rect = None   # 预览坐标 (cx, cy, w, h)，每帧更新

        self._build_shell()
        self._after_id = self.after(33, self._tick)

    # ================= 状态 =================

    def has_project(self) -> bool:
        return self.cfg is not None

    def _current_frame_t(self) -> float:
        return round(self.t * self.fps) / self.fps

    # ================= UI 骨架 =================

    def _build_shell(self):
        # 预览画面
        self.canvas = tk.Canvas(self, width=PREVIEW_MAX_W, height=PREVIEW_MAX_H,
                                bg="#202024", highlightthickness=0)
        self.canvas.pack(padx=8, pady=(8, 4))
        self.canvas.bind("<Button-1>", self._kf_press)
        self.canvas.bind("<Escape>", lambda _e: self.end_mouth_pick())
        self.canvas.bind("<MouseWheel>", self._mouth_wheel)
        self.canvas.bind("<Button-3>", self._mouth_rot_press)
        self.canvas.bind("<B3-Motion>", self._mouth_rot_motion)
        self.canvas.bind("<ButtonRelease-3>", self._mouth_rot_release)
        self.canvas.bind("<Button-4>", self._mouth_wheel)   # Linux 兼容
        self.canvas.bind("<Button-5>", self._mouth_wheel)
        self.canvas.bind("<B1-Motion>", self._kf_motion)
        self.canvas.bind("<ButtonRelease-1>", self._kf_release)
        self.canvas.create_text(
            PREVIEW_MAX_W // 2, PREVIEW_MAX_H // 2,
            text="选好立绘、口型和 MIDI/音频后，这里自动加载预览",
            fill="#888c94", font=("Microsoft YaHei UI", 11), width=400)

        self.info_var = tk.StringVar(value="")
        ttk.Label(self, textvariable=self.info_var,
                  font=("Consolas", 9)).pack(anchor="w", padx=10)

        # 播放控制
        ctrl = ttk.Frame(self, padding=(8, 2, 8, 0))
        ctrl.pack(fill="x")
        self.play_btn = ttk.Button(ctrl, text="▶ 播放", width=7,
                                   command=self.toggle_play, state="disabled")
        self.play_btn.pack(side="left")
        self.step_btns = []
        for label, frames in (("⏮ 1秒", -1), ("◀ 1帧", -1), ("1帧 ▶", 1),
                              ("1秒 ⏭", 1)):
            b = ttk.Button(ctrl, text=label, width=6, state="disabled",
                           command=lambda f=frames: self.step(f))
            b.pack(side="left", padx=2)
            self.step_btns.append(b)
        self.loop_var = tk.BooleanVar(value=False)
        self.loop_chk = ttk.Checkbutton(ctrl, text="循环",
                                        variable=self.loop_var, state="disabled")
        self.loop_chk.pack(side="left", padx=(8, 0))

        # 时间轴条
        self.bar = tk.Canvas(self, height=52, bg="#fbfbfc",
                             highlightthickness=1, highlightbackground="#d9dce3")
        self.bar.pack(fill="x", padx=8, pady=4)
        self.bar.bind("<Button-1>", self._bar_seek)
        self.bar.bind("<B1-Motion>", self._bar_seek)
        self.bar.bind("<Configure>", lambda e: self._draw_bar())

        # 覆盖编辑
        ov = ttk.LabelFrame(self, text="覆盖当前帧口型（改完直接点「开始生成」即生效）",
                            padding=(6, 3))
        ov.pack(fill="x", padx=8, pady=2)
        # 第一行：口型按钮（内置 + 自定义，load 时动态重建）
        self.shapes_frame = ttk.Frame(ov)
        self.shapes_frame.pack(fill="x")
        self._rebuild_shape_buttons()
        # 第二行：恢复自动 + hold 开关
        ov2 = ttk.Frame(ov)
        ov2.pack(fill="x")
        self.auto_btn = ttk.Button(ov2, text="恢复自动", width=7, state="disabled",
                                   command=self._clear_override)
        self.auto_btn.pack(side="left", padx=2)
        self.hold_var = tk.BooleanVar(value=False)
        self.hold_chk = ttk.Checkbutton(
            ov2, text="保持到下一次口型变化（否则仅此一帧）",
            variable=self.hold_var, state="disabled")
        self.hold_chk.pack(side="left", padx=8)

        # 覆盖导航 + 撤销
        ops = ttk.Frame(self, padding=(8, 0, 8, 2))
        ops.pack(fill="x")
        self.prev_ov_btn = ttk.Button(ops, text="◀ 上一覆盖", width=9,
                                      state="disabled",
                                      command=lambda: self._jump_override(-1))
        self.prev_ov_btn.pack(side="left")
        self.next_ov_btn = ttk.Button(ops, text="下一覆盖 ▶", width=9,
                                      state="disabled",
                                      command=lambda: self._jump_override(1))
        self.next_ov_btn.pack(side="left", padx=4)
        self.clear_btn = ttk.Button(ops, text="清空覆盖", width=9,
                                    state="disabled", command=self._clear_all)
        self.clear_btn.pack(side="left", padx=4)
        self.undo_btn = ttk.Button(ops, text="撤销", width=6, state="disabled",
                                   command=self._undo)
        self.undo_btn.pack(side="right")
        self.redo_btn = ttk.Button(ops, text="重做", width=6, state="disabled",
                                   command=self._redo)
        self.redo_btn.pack(side="right", padx=4)

        # 工程文件
        proj = ttk.Frame(self, padding=(8, 0, 8, 8))
        proj.pack(fill="x")
        self.save_btn = ttk.Button(proj, text="保存工程文件", width=12,
                                   state="disabled", command=self._save_project)
        self.save_btn.pack(side="left")
        ttk.Button(proj, text="打开工程文件", width=12,
                   command=self._load_project).pack(side="left", padx=6)
        ttk.Label(proj, text="工程 = 素材 + 全部参数 + 帧覆盖",
                  foreground="#6a737d").pack(side="left", padx=8)

    def _rebuild_shape_buttons(self):
        """按当前可用素材重建口型按钮：内置 6 个 + 自定义口型追加在后。"""
        for w in self.shapes_frame.winfo_children():
            w.destroy()
        names = list(SHAPES)
        if self.cfg:
            for k in self.cfg["mouth"]["shapes"]:
                if k not in names:
                    names.append(k)
        for s in names:
            label = SHAPE_LABEL.get(s, s)
            ttk.Button(self.shapes_frame, text=label,
                       width=max(5, len(label) + 1),
                       command=lambda x=s: self._apply_override(x)
                       ).pack(side="left", padx=2, pady=2)

    def _set_enabled(self, enabled: bool):
        st = "normal" if enabled else "disabled"
        self.play_btn.configure(state=st)
        for b in self.step_btns:
            b.configure(state=st)
        self.loop_chk.configure(state=st)
        for b in self.shapes_frame.winfo_children():
            b.configure(state=st)
        self.auto_btn.configure(state=st)
        self.hold_chk.configure(state=st)
        self.save_btn.configure(state=st)
        self.prev_ov_btn.configure(state=st)
        self.next_ov_btn.configure(state=st)
        self.clear_btn.configure(state=st)
        self._update_buttons()

    def _apply_demo_state(self):
        """演示模式：播放/定格可用，步进/覆盖/工程不可用。"""
        self.play_btn.configure(state="normal")
        for b in self.step_btns:
            b.configure(state="disabled")
        self.loop_chk.configure(state="disabled")
        self.loop_var.set(True)
        for b in self.shapes_frame.winfo_children():
            b.configure(state="normal")
        self.auto_btn.configure(state="normal", text="自动循环")
        self.hold_chk.configure(state="disabled")
        for b in (self.prev_ov_btn, self.next_ov_btn, self.clear_btn,
                  self.save_btn):
            b.configure(state="disabled")
        self._update_buttons()

    def reset(self):
        """素材被取消/清空后回到占位状态。覆盖表保留（重新选回素材时不丢）。"""
        self.pause()
        try:
            self.player.close()
        except Exception:
            pass
        self.player = SilentClock(0.0)
        self.cfg = None
        self.assets = None
        self.pcfg = None
        self.demo_mode = False
        self.demo_hold = None
        self.syllables = []
        self.base_timeline = None
        self.effective = None
        self.duration = 0.0
        self.t = 0.0
        self.blinks = []
        self.canvas.configure(width=PREVIEW_MAX_W, height=PREVIEW_MAX_H)
        try:
            self.canvas.delete("all")
            self.canvas.create_text(
                PREVIEW_MAX_W // 2, PREVIEW_MAX_H // 2,
                text="选好立绘、口型和 MIDI/音频后，这里自动加载预览",
                fill="#888c94", font=("Microsoft YaHei UI", 11), width=400)
        except tk.TclError:
            pass
        self.info_var.set("")
        self._rebuild_shape_buttons()
        self._set_enabled(False)
        self._draw_bar()

    # ================= 演示模式（无乐谱时） =================

    def load_demo(self, cfg):
        """无乐谱时的口型循环演示：弹跳/呼吸/眨眼/缩放全部实时生效。"""
        self.pause()
        try:
            self.player.close()
        except Exception:
            pass

        self.demo_mode = True
        self.demo_hold = None
        self._demo_hold_tl = None
        self.cfg = cfg
        self.syllables = []
        self.base_timeline = None
        self.effective = None
        self.fps = cfg["fps"]
        self.overrides = OverrideTable()
        self.undo_stack.clear()
        self.redo_stack.clear()

        # 预览缩放
        p = min(1.0, PREVIEW_MAX_W / cfg["canvas"]["width"],
                PREVIEW_MAX_H / cfg["canvas"]["height"])
        self.pcfg = json.loads(json.dumps(cfg))
        if p < 1.0:
            from gui import _scale_cfg_inplace
            _scale_cfg_inplace(self.pcfg, p)
        self.assets = Assets(self.pcfg)
        self.canvas.configure(width=self.pcfg["canvas"]["width"],
                              height=self.pcfg["canvas"]["height"])

        # 循环脚本时间轴 + 眨眼
        avail = set(self.pcfg["mouth"]["shapes"].keys())
        script = [s if s in avail else "closed" for s in DEMO_SEQ]
        self.demo_timeline = Timeline(
            intervals=[(i * DEMO_STEP, (i + 1) * DEMO_STEP, s)
                       for i, s in enumerate(script)],
            default_shape="closed")
        self.demo_dur = len(script) * DEMO_STEP
        self.blinks = _blink_windows(self.pcfg, self.demo_dur)

        self.duration = self.demo_dur
        self.player = SilentClock(self.demo_dur)
        self.t = 0.0
        self._rebuild_shape_buttons()
        self._apply_demo_state()
        self.info_var.set("演示模式：口型循环 · 改左侧参数实时生效 · 选好乐谱后自动切换到时间轴")
        self.play()

    # ================= 加载 / 重建（时间轴模式） =================

    def load(self, cfg, syllables, timeline, duration, pcm,
             keep_overrides: bool = False, keep_time: bool = False):
        """就绪/重建。keep_overrides=True 用于参数变化时保留帧覆盖。"""
        old_t = self.t if keep_time else 0.0
        self.pause()
        try:
            self.player.close()
        except Exception:
            pass

        self.demo_mode = False
        self.demo_hold = None
        self._demo_hold_tl = None
        self.cfg = cfg
        self.syllables = syllables
        self.base_timeline = timeline
        self.duration = duration
        self.fps = cfg["fps"]

        # 预览缩放
        p = min(1.0, PREVIEW_MAX_W / cfg["canvas"]["width"],
                PREVIEW_MAX_H / cfg["canvas"]["height"])
        self.pcfg = json.loads(json.dumps(cfg))
        if p < 1.0:
            from gui import _scale_cfg_inplace
            _scale_cfg_inplace(self.pcfg, p)
        self.assets = Assets(self.pcfg)

        W = self.pcfg["canvas"]["width"]
        H = self.pcfg["canvas"]["height"]
        self.canvas.configure(width=W, height=H)

        # 音频
        if pcm is not None:
            try:
                self.player = AudioPlayer(pcm[0], pcm[1])
            except Exception:
                self.player = SilentClock(duration)
        else:
            self.player = SilentClock(duration)

        # 眨眼与最终渲染同一逻辑（随机节奏，每次加载不同）
        self.blinks = _blink_windows(self.pcfg, duration)

        if not keep_overrides:
            self.overrides = OverrideTable()
            self.undo_stack.clear()
            self.redo_stack.clear()
        self.effective = self.overrides.splice(self.base_timeline, self.fps)
        self._rebuild_shape_buttons()

        self.t = min(old_t, duration)
        self.player.seek(self.t)
        self.auto_btn.configure(text="恢复自动")
        self._set_enabled(True)
        self._render_frame()

    # ================= 播放控制 =================

    def toggle_play(self):
        if not self.has_project():
            return
        if self.playing:
            self.pause()
        else:
            self.play()

    def play(self):
        if not self.has_project():
            return
        if self.t >= self.duration - 1e-3:
            self.t = 0.0
        self.player.seek(self.t)
        self.player.play()
        self.playing = True
        self.play_btn.configure(text="⏸ 暂停")

    def pause(self):
        if self.player:
            self.player.pause()
        self.playing = False
        try:
            self.play_btn.configure(text="▶ 播放")
        except tk.TclError:
            pass

    def seek(self, t: float):
        if not self.has_project():
            return
        self.t = max(0.0, min(t, self.duration))
        self.player.seek(self.t)
        self._render_frame()

    def step(self, frames: int):
        """frames=±1 步进一帧；±fps 步进一秒。"""
        self.pause()
        cur = round(self.t * self.fps) / self.fps
        self.seek(cur + frames / self.fps)

    def _tick(self):
        try:
            if self.playing and self.has_project():
                self.t = min(self.player.position(), self.duration)
                if self.player.at_end:
                    if self.loop_var.get():
                        self.seek(0.0)
                        self.player.play()
                    else:
                        self.pause()
                self._render_frame()
            self._after_id = self.after(33, self._tick)
        except tk.TclError:
            pass

    # ================= 画面 =================

    def _render_frame(self):
        if not self.has_project():
            return
        try:
            if self.demo_mode:
                # 演示模式：定格优先，否则循环脚本
                if self.demo_hold is not None:
                    if self._demo_hold_tl is None:
                        self._demo_hold_tl = Timeline(
                            intervals=[(0.0, 9999.0, self.demo_hold)],
                            default_shape="closed")
                    tl = self._demo_hold_tl
                else:
                    tl = self.demo_timeline
                fr = compose_frame(self.assets, self.pcfg, tl,
                                   self.t % self.demo_dur, self.blinks)
            else:
                fr = compose_frame(self.assets, self.pcfg, self.effective,
                                   self.t, self.blinks)
            # 记录立绘当前帧矩形（预览坐标），供关键帧拖柄命中
            try:
                from lipsync.renderer import plan_frame
                tl_now = (self._demo_hold_tl or self.demo_timeline) \
                    if self.demo_mode else self.effective
                t_now = (self.t % self.demo_dur) if self.demo_mode else self.t
                _, sprites_now = plan_frame(self.assets, self.pcfg, tl_now,
                                            t_now, self.blinks)
                self._mouth_rect = None
                for s in sprites_now:
                    if s[0].startswith("swap") or s[0] == "char":
                        self._char_rect = (s[2], s[3], s[4], s[5])
                    elif s[0].startswith("mouth"):
                        self._mouth_rect = (s[2], s[3], s[4], s[5])
            except Exception:
                pass
            if not self.pcfg["canvas"].get("background"):
                # 透明背景在预览里垫浅灰底，方便看清
                base = Image.new("RGBA", fr.size, (233, 235, 238, 255))
                base.alpha_composite(fr)
                fr = base
            self._photo = ImageTk.PhotoImage(fr)
            self.canvas.delete("all")
            self.canvas.create_image(0, 0, anchor="nw",
                                     image=self._photo, tags="f")
            self._draw_kf_handles()
            self._draw_mouth_box()
            self._update_info()
            self._draw_bar()
        except tk.TclError:
            pass

    def _update_info(self):
        if self.demo_mode:
            hold = f" · 定格 {SHAPE_LABEL.get(self.demo_hold, self.demo_hold)}" if self.demo_hold else ""
            self.info_var.set(
                "演示模式：口型循环 · 改左侧参数实时生效 · 选好乐谱后自动切换到时间轴" + hold)
            return
        frame_no = int(round(self.t * self.fps))
        auto = self.base_timeline.shape_at(self.t)
        covered = self.overrides.eval(self.t, self.base_timeline, self.fps)
        lyric = ""
        for sy in self.syllables:
            if sy.start <= self.t < sy.end and sy.text:
                lyric = sy.text
                break
        status = f"覆盖→{covered}" if covered else "自动"
        self.info_var.set(
            f"{_fmt_tc(self.t)} / {_fmt_tc(self.duration)}   "
            f"第 {frame_no} 帧   歌词「{lyric}」  自动口型 {auto}   [{status}]   "
            f"覆盖 {len(self.overrides)} 条")

    # ================= 时间轴条 =================

    def _draw_bar(self):
        c = self.bar
        try:
            c.delete("all")
            w = max(c.winfo_width(), 100)
            dur = max(self.duration, 1e-6)

            def x(t):
                return t / dur * (w - 20) + 10

            if self.has_project() and not self.demo_mode:
                step = 1.0 if dur < 120 else (5.0 if dur < 600 else 30.0)
                t = 0.0
                while t <= dur:
                    c.create_line(x(t), 34, x(t), 44, fill="#b4b2a9", width=1)
                    c.create_text(x(t), 46, text=f"{int(t)}s",
                                  font=("Consolas", 8), fill="#6a737d", anchor="n")
                    t += step
                for o in self.overrides.items:
                    xx = x(o.t)
                    c.create_line(xx, 10, xx, 34, fill="#d04040",
                                  width=3 if o.hold else 2)
            elif self.demo_mode:
                c.create_text(w / 2, 26, text="演示模式（选好乐谱后这里变成时间轴）",
                              fill="#9aa0a6", font=("Microsoft YaHei UI", 9))
            else:
                c.create_text(w / 2, 26, text="时间轴（素材就绪后可用）",
                              fill="#9aa0a6", font=("Microsoft YaHei UI", 9))

            px = x(self.t)
            c.create_line(px, 6, px, 44, fill="#3d6fe0", width=2)
            c.create_polygon(px - 5, 6, px + 5, 6, px, 14, fill="#3d6fe0")
        except tk.TclError:
            pass

    def _bar_seek(self, event):
        if not self.has_project():
            return
        w = max(self.bar.winfo_width(), 100)
        t = (event.x - 10) / max(w - 20, 1) * self.duration
        self.pause()
        self.seek(t)

    # ================= 覆盖编辑 =================

    # ================= 双关键帧拖柄 =================

    _KF_COLORS = {
        "box": "#4ea1ff",      # 立绘包围框/中心手柄
        "edge": "#ff9f43",     # 缩放手柄
        "a": "#7ec8ff",        # A 关键帧姿态标识
        "b": "#ff8a7a",        # B 关键帧姿态标识
        "hint": "#aab0ba",
    }

    def _kf_editing(self) -> bool:
        return (self.has_project() and not self.demo_mode
                and bool(self.app.adv_vars["kf_enabled"].get()))

    # ---------------- 拖嘴（贴嘴模式）----------------

    def _mouth_conv(self) -> float:
        """预览坐标 = 原图坐标 × 该比例。"""
        try:
            return self.pcfg["canvas"]["width"] / max(1, self.assets.character.width)
        except Exception:
            return 1.0

    def begin_mouth_pick(self) -> bool:
        """进入"拖动嘴巴"模式；返回 False 表示当前不是贴嘴模式。"""
        if not (self.has_project() and self.pcfg):
            return False
        if (self.pcfg.get("mouth") or {}).get("mode") != "overlay":
            return False
        self._mouth_pick = True
        self._mouth_drag = False
        f = self._mouth_conv()
        m = self.pcfg["mouth"]
        self._mouth_img_x = float(m.get("anchor_x", 0)) / max(f, 1e-6)
        self._mouth_img_y = float(m.get("anchor_y", 0)) / max(f, 1e-6)
        try:
            self.canvas.configure(cursor="crosshair")
            self.canvas.focus_set()
        except Exception:
            pass
        return True

    def _mouth_wheel(self, e):
        """拖嘴模式下滚轮缩放嘴巴。"""
        if not (self._mouth_pick and self.pcfg):
            return None
        delta = getattr(e, "delta", 0) or 0
        if getattr(e, "num", None) == 4:
            delta = 120
        elif getattr(e, "num", None) == 5:
            delta = -120
        if not delta:
            return None
        step = 1.12 if delta > 0 else (1 / 1.12)
        m = self.pcfg["mouth"]
        cur = float(m.get("scale", 0.9))
        m["scale"] = max(0.05, min(5.0, cur * step))
        self._render_frame()
        # 停手 0.5 秒后再把数值写回界面参数（避免每次滚轮都触发重建）
        if self._mouth_sync_id:
            try:
                self.after_cancel(self._mouth_sync_id)
            except Exception:
                pass
        self._mouth_sync_id = self.after(500, self._sync_mouth_scale)
        return "break"

    # ---------------- 嘴巴变换框（点选 + 手柄）----------------

    BOX_COLOR = "#4a9eff"
    HANDLE_HALF = 5          # 角手柄半边长（画布像素）
    ROT_GAP = 26             # 旋转手柄离框顶的距离

    def _mouth_geom(self):
        """返回 (四角坐标, 旋转手柄坐标, (left, top, right, bottom))。"""
        r = self._mouth_rect
        if not r:
            return None
        cx, cy, w, h = r
        half_w, half_h = max(w / 2, 14), max(h / 2, 14)
        left, right = cx - half_w, cx + half_w
        top, bottom = cy - half_h, cy + half_h
        corners = {"nw": (left, top), "ne": (right, top),
                   "sw": (left, bottom), "se": (right, bottom)}
        return corners, (cx, top - self.ROT_GAP), (left, top, right, bottom)

    def _draw_mouth_box(self):
        if not self._mouth_selected:
            return
        g = self._mouth_geom()
        if not g:
            return
        corners, rot, (l, t, r, b) = g
        c = self.canvas
        col = self.BOX_COLOR
        c.create_rectangle(l, t, r, b, outline=col, dash=(4, 3), width=1,
                           tags="mouthbox")
        c.create_line((l + r) / 2, t, rot[0], rot[1], fill=col, width=1,
                      tags="mouthbox")
        c.create_oval(rot[0] - 6, rot[1] - 6, rot[0] + 6, rot[1] + 6,
                      outline=col, fill="#ffffff", width=1.5, tags="mouthbox")
        k = self.HANDLE_HALF
        for hx, hy in corners.values():
            c.create_rectangle(hx - k, hy - k, hx + k, hy + k,
                               outline=col, fill="#ffffff", width=1,
                               tags="mouthbox")

    def _mouth_hit(self, x, y):
        """命中检测：rotate / nw / ne / sw / se / move / outside。"""
        g = self._mouth_geom()
        if not g:
            return None
        corners, rot, (l, t, r, b) = g
        if (x - rot[0]) ** 2 + (y - rot[1]) ** 2 <= 121:
            return "rotate"
        k = self.HANDLE_HALF + 4
        for name, (hx, hy) in corners.items():
            if abs(x - hx) <= k and abs(y - hy) <= k:
                return name
        if l - 3 <= x <= r + 3 and t - 3 <= y <= b + 3:
            return "move"
        return "outside"

    def _begin_mouth_op(self, kind, e):
        m = self.pcfg["mouth"]
        cx, cy = (self._mouth_rect[0], self._mouth_rect[1]) if self._mouth_rect else (0, 0)
        self._mouth_op = {
            "kind": kind, "x0": e.x, "y0": e.y,
            "cx": cx, "cy": cy,
            "scale0": float(m.get("scale", 0.9) or 0.9),
            "rot0": float(m.get("rotation", 0) or 0),
        }
        cursors = {"rotate": "exchange", "move": "fleur",
                   "nw": "size_nw_se", "se": "size_nw_se",
                   "ne": "size_ne_sw", "sw": "size_ne_sw"}
        try:
            self.canvas.configure(cursor=cursors.get(kind, "crosshair"))
        except Exception:
            pass

    def _mouth_op_motion(self, e):
        op = self._mouth_op
        if not op or not self.pcfg:
            return
        m = self.pcfg["mouth"]
        kind = op["kind"]
        if kind == "move":
            cw = max(1, self.pcfg["canvas"]["width"])
            ch = max(1, self.pcfg["canvas"]["height"])
            nx = max(0.0, min(float(cw), float(e.x)))
            ny = max(0.0, min(float(ch), float(e.y)))
            m["_drag"] = (nx, ny)
        elif kind == "rotate":
            import math
            cx, cy = op["cx"], op["cy"]
            a0 = math.atan2(op["y0"] - cy, op["x0"] - cx)
            a1 = math.atan2(e.y - cy, e.x - cx)
            rot = op["rot0"] + math.degrees(a1 - a0)
            while rot > 180:
                rot -= 360
            while rot < -180:
                rot += 360
            m["rotation"] = rot
        else:  # 四角缩放
            # 直接看"拖了多远"：往外拖变大、往里拖变小（往右下 = 放大）
            _d = ((e.x - op["x0"]) + (e.y - op["y0"])) / 2.0
            m["scale"] = max(0.05, min(6.0, op["scale0"] * (1.0 + _d / 200.0)))
        self._render_frame()
        app = getattr(self, "app", None)
        if app is not None and kind != "move":
            try:
                if kind == "rotate":
                    app.status_var.set(f"旋转 {m.get('rotation', 0):+.0f}°")
                else:
                    app.status_var.set(f"大小 {m.get('scale', 0) * 100:.0f}%")
            except Exception:
                pass

    def _end_mouth_op(self):
        op = self._mouth_op
        self._mouth_op = None
        if not op or not self.pcfg:
            return
        m = self.pcfg["mouth"]
        kind = op["kind"]
        app = getattr(self, "app", None)
        if kind == "move":
            drag = m.pop("_drag", None)
            if drag:
                cx = float(self.pcfg["character"]["x"])
                cy = float(self.pcfg["character"]["y"])
                sc = float(self.pcfg["character"].get("scale", 1.0) or 1.0)
                ax = cx + (drag[0] - cx) / sc
                ay = cy + (drag[1] - cy) / sc
                m["anchor_x"], m["anchor_y"] = ax, ay
                f = max(self._mouth_conv(), 1e-6)
                self._mouth_img_x, self._mouth_img_y = ax / f, ay / f
        # 参数写回界面并保存位置
        if app is not None and hasattr(app, "adv_vars"):
            try:
                if kind == "rotate":
                    app.adv_vars["mouth_rotation"].set(f"{m.get('rotation', 0):.1f}")
                elif kind != "move":
                    app.adv_vars["mouth_scale"].set(f"{m.get('scale', 0.9):.3f}")
                if kind == "move" or hasattr(app, "_on_mouth_picked"):
                    app._on_mouth_picked(getattr(self, "_mouth_img_x", 0.0),
                                         getattr(self, "_mouth_img_y", 0.0))
            except Exception:
                pass
        self._render_frame()
        try:
            self.canvas.configure(cursor="")
        except Exception:
            pass

    def select_mouth(self) -> bool:
        """选中嘴巴，显示变换框（供按钮调用）。"""
        if not self.has_project():
            return False
        self._mouth_selected = True
        self._render_frame()
        return True

    def clear_mouth_selection(self):
        self._mouth_selected = False
        self._mouth_op = None
        self._render_frame()

    def _mouth_rot_press(self, e):
        if not (self._mouth_pick and self.pcfg):
            return
        cur = float(self.pcfg["mouth"].get("rotation", 0) or 0)
        self._mouth_rot_drag = (e.x, cur)
        try:
            self.canvas.configure(cursor="sb_h_double_arrow")
        except Exception:
            pass

    def _mouth_rot_motion(self, e):
        if not self._mouth_rot_drag or not self.pcfg:
            return
        x0, base = self._mouth_rot_drag
        # 水平拖动 1 像素 = 0.6 度；按住 Shift 更精细（0.15 度）
        step = 0.15 if (e.state & 0x0001) else 0.6
        rot = base + (e.x - x0) * step
        while rot > 180:
            rot -= 360
        while rot < -180:
            rot += 360
        self.pcfg["mouth"]["rotation"] = rot
        self._render_frame()
        app = getattr(self, "app", None)
        if app is not None:
            try:
                app.status_var.set(
                    f"嘴部旋转：{rot:+.0f}°（水平拖动调整，按住 Shift 精细）")
            except Exception:
                pass

    def _mouth_rot_release(self, _e):
        if not self._mouth_rot_drag or not self.pcfg:
            return
        self._mouth_rot_drag = None
        try:
            self.canvas.configure(cursor="crosshair")
        except Exception:
            pass
        app = getattr(self, "app", None)
        rot = float(self.pcfg["mouth"].get("rotation", 0) or 0)
        if app is not None and hasattr(app, "adv_vars"):
            try:
                app.adv_vars["mouth_rotation"].set(f"{rot:.1f}")
            except Exception:
                pass

    def _sync_mouth_scale(self):
        self._mouth_sync_id = None
        if not self.pcfg:
            return
        app = getattr(self, "app", None)
        if app is None or not hasattr(app, "adv_vars"):
            return
        try:
            app.adv_vars["mouth_scale"].set(f"{self.pcfg['mouth']['scale']:.3f}")
            app.status_var.set(
                f"嘴部大小：{self.pcfg['mouth']['scale'] * 100:.0f}%（滚轮继续调，Esc 退出）")
        except Exception:
            pass

    def end_mouth_pick(self):
        self._mouth_pick = False
        self._mouth_drag = False
        try:
            self.canvas.configure(cursor="")
        except Exception:
            pass

    def _mouth_set_to(self, px: float, py: float):
        if not self.pcfg:
            return
        cw = max(1, self.pcfg["canvas"]["width"])
        ch = max(1, self.pcfg["canvas"]["height"])
        nx = max(0.0, min(float(cw), float(px)))
        ny = max(0.0, min(float(ch), float(py)))
        m = self.pcfg["mouth"]
        # 拖动期间只记"鼠标位置"，不改 anchor：渲染时跳过动作变换，嘴就贴着鼠标
        m["_drag"] = (nx, ny)
        self._render_frame()

    def _kf_scale(self) -> float:
        """预览画布像素 → 全尺寸画布像素 的换算系数。"""
        if not (self.cfg and self.pcfg):
            return 1.0
        return self.cfg["canvas"]["width"] / max(1, self.pcfg["canvas"]["width"])

    def _kf_handles(self) -> dict:
        """当前手柄坐标（预览像素）：中心 + 四边中点。"""
        if not self._char_rect:
            return {}
        cx, cy, w, h = self._char_rect
        return {
            "pos": (cx, cy),
            "sx_l": (cx - w / 2, cy), "sx_r": (cx + w / 2, cy),
            "sy_t": (cx, cy - h / 2), "sy_b": (cx, cy + h / 2),
        }

    def _draw_kf_handles(self):
        """关键帧编辑时画：立绘包围框 + 中心/缩放手柄 + A/B 姿态虚线标识。"""
        if not self._kf_editing() or not self._char_rect:
            return
        c = self.canvas
        col = self._KF_COLORS
        cx, cy, w, h = self._char_rect
        # 立绘包围框
        c.create_rectangle(cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2,
                           outline=col["box"], dash=(4, 3), width=1, tags="kf")
        # A/B 姿态标识（已设置的才画，全尺寸坐标 → 预览坐标）
        r = 1.0 / self._kf_scale()
        base_cx = self.pcfg["character"]["x"]
        base_cy = self.pcfg["character"]["y"]
        base_w = self.assets.character.width * self.pcfg["character"].get("scale", 1.0)
        base_h = self.assets.character.height * self.pcfg["character"].get("scale", 1.0)
        for key, color in (("a", col["a"]), ("b", col["b"])):
            pose = self.app.kf_points.get(key)
            if not pose:
                continue
            px = base_cx + pose[0] * r
            py = base_cy + pose[1] * r
            pw = base_w * pose[2]
            ph = base_h * pose[3]
            c.create_rectangle(px - pw / 2, py - ph / 2, px + pw / 2, py + ph / 2,
                               outline=color, dash=(2, 2), width=1, tags="kf")
            c.create_text(px - pw / 2, py - ph / 2 - 8, text=key.upper(),
                          fill=color, font=("Microsoft YaHei UI", 9, "bold"),
                          anchor="w", tags="kf")
        # 手柄：中心圆点 + 四边方块
        hd = self._kf_handles()
        if not hd:
            return
        x, y = hd["pos"]
        c.create_oval(x - 6, y - 6, x + 6, y + 6, fill=col["box"],
                      outline="white", width=1, tags="kf")
        for k in ("sx_l", "sx_r", "sy_t", "sy_b"):
            x, y = hd[k]
            c.create_rectangle(x - 5, y - 5, x + 5, y + 5, fill=col["edge"],
                               outline="white", width=1, tags="kf")
        # 操作提示
        c.create_text(8, 8, anchor="nw", tags="kf",
                      text="拖中心点移动 · 拖左右方块调横向 · 拖上下方块调纵向\n"
                           "调好后点「设为A/B关键帧」固化姿态",
                      fill=col["hint"], font=("Microsoft YaHei UI", 8))

    def _kf_press(self, e):
        # ① 已选中嘴巴：先判断手柄 / 框内 / 框外
        if self._mouth_selected:
            hit = self._mouth_hit(e.x, e.y)
            if hit and hit != "outside":
                self._begin_mouth_op(hit, e)
                return
            self._mouth_selected = False
            self._render_frame()
        # ② 点在嘴巴上：选中并直接可拖
        if self._mouth_rect:
            mx, my, mw, mh = self._mouth_rect
            if (abs(e.x - mx) <= max(mw / 2, 8) and abs(e.y - my) <= max(mh / 2, 8)):
                self._mouth_selected = True
                self._begin_mouth_op("move", e)
                self._render_frame()
                return
        # ③ 旧的"拖嘴模式"（保留兼容）
        if self._mouth_pick:
            self._mouth_drag = True
            self._mouth_set_to(e.x, e.y)
            return
        if not self._kf_editing():
            return
        hd = self._kf_handles()
        if not hd:
            return

        # 优先命中手柄（14px 半径）；否则落在立绘包围框内也算移动
        best, best_d = None, 14.0
        for k, (x, y) in hd.items():
            d = ((e.x - x) ** 2 + (e.y - y) ** 2) ** 0.5
            if d < best_d:
                best, best_d = k, d
        if best is None:
            cx, cy, w, h = self._char_rect
            if abs(e.x - cx) <= w / 2 and abs(e.y - cy) <= h / 2:
                best = "pos"
        if best is None:
            return
        mode = {"pos": "pos", "sx_l": "sx", "sx_r": "sx",
                "sy_t": "sy", "sy_b": "sy"}[best]
        self._kf_drag = (mode, e.x, e.y, list(self.kf_pose))
        self._kf_apply_override()

    def _kf_motion(self, e):
        if self._mouth_op:
            self._mouth_op_motion(e)
            return
        if self._mouth_pick and self._mouth_drag:
            self._mouth_set_to(e.x, e.y)
            return
        if not self._kf_drag:
            return
        mode, x0, y0, base = self._kf_drag
        r = self._kf_scale()          # 预览像素 → 全画布像素
        dx, dy = (e.x - x0) * r, (e.y - y0) * r
        pose = list(base)
        if mode == "pos":
            pose[0] = base[0] + dx
            pose[1] = base[1] + dy
        elif mode == "sx":
            pose[2] = max(0.1, base[2] * (1.0 + dx / 200.0))
        else:
            pose[3] = max(0.1, base[3] * (1.0 + dy / 200.0))
        self.kf_pose = pose
        self._kf_apply_override()
        self._render_frame()

    def _kf_release(self, _e):
        if self._mouth_op:
            self._end_mouth_op()
            return
        if self._mouth_pick and self._mouth_drag:
            self._mouth_drag = False
            m = self.pcfg.get("mouth") if self.pcfg else None
            drag = m.pop("_drag", None) if m else None
            if m and drag:
                # 画布坐标 → 基准坐标：抵消立绘缩放与位移（动作部分不写入）
                cx = float(self.pcfg["character"]["x"])
                cy = float(self.pcfg["character"]["y"])
                s = float(self.pcfg["character"].get("scale", 1.0) or 1.0)
                ax = cx + (drag[0] - cx) / s
                ay = cy + (drag[1] - cy) / s
                m["anchor_x"], m["anchor_y"] = ax, ay
                f = max(self._mouth_conv(), 1e-6)
                self._mouth_img_x = ax / f
                self._mouth_img_y = ay / f
                self._render_frame()
            app = getattr(self, "app", None)
            if app is not None and hasattr(app, "_on_mouth_picked"):
                app._on_mouth_picked(getattr(self, "_mouth_img_x", 0.0),
                                     getattr(self, "_mouth_img_y", 0.0))
            return
        if not self._kf_drag:
            return
        self._kf_drag = None
        # 松手后姿态保留显示（不弹回）；点"设为A/B关键帧"才固化并回到补间
        self._render_frame()

    def _kf_apply_override(self):
        """拖动期间把当前姿态直接注入预览配置（只影响预览，不进渲染）。"""
        if not (self.has_project() and self.pcfg):
            return
        r = 1.0 / self._kf_scale()    # 全画布 → 预览画布
        kf = self.pcfg["character"].setdefault("keyframe", {})
        kf["enabled"] = True
        kf["_pose_override"] = (self.kf_pose[0] * r, self.kf_pose[1] * r,
                                self.kf_pose[2], self.kf_pose[3])

    def _apply_override(self, shape: str):
        if not self.has_project():
            return
        if self.demo_mode:
            # 演示模式下口型按钮 = 定格
            self.demo_hold = shape
            self._demo_hold_tl = None
            self._render_frame()
            return
        t = self._current_frame_t()
        hold = self.hold_var.get()
        old = self.overrides.set(t, shape, hold)
        self.undo_stack.append(("set", old, FrameOverride(t, shape, hold)))
        self.redo_stack.clear()
        self._trim_undo()
        self._after_edit()

    def _clear_override(self):
        if self.demo_mode:
            # 演示模式下"自动循环" = 解除定格
            self.demo_hold = None
            self._render_frame()
            return
        removed = self.overrides.remove_at(self._current_frame_t(),
                                           self.base_timeline, self.fps)
        if removed is None:
            self.app.status_var.set("当前位置没有覆盖")
            return
        self.undo_stack.append(("remove", removed, None))
        self.redo_stack.clear()
        self._trim_undo()
        self._after_edit()

    def _clear_all(self):
        if not len(self.overrides):
            return
        if not messagebox.askyesno("清空覆盖",
                                   f"确定删除全部 {len(self.overrides)} 条覆盖？",
                                   parent=self.winfo_toplevel()):
            return
        old = self.overrides.clear()
        self.undo_stack.append(("clear_all", old, None))
        self.redo_stack.clear()
        self._trim_undo()
        self._after_edit()

    def _jump_override(self, direction: int):
        items = self.overrides.items
        if not items:
            return
        ts = [o.t for o in items]
        if direction > 0:
            nxt = [x for x in ts if x > self.t + 1e-3]
            target = nxt[0] if nxt else ts[0]
        else:
            prv = [x for x in ts if x < self.t - 1e-3]
            target = prv[-1] if prv else ts[-1]
        self.pause()
        self.seek(target)

    def _after_edit(self):
        self.effective = self.overrides.splice(self.base_timeline, self.fps)
        self._update_buttons()
        self._render_frame()
        self.app._save_settings()  # 覆盖表随设置一起记忆

    def _trim_undo(self):
        if len(self.undo_stack) > UNDO_LIMIT:
            del self.undo_stack[: len(self.undo_stack) - UNDO_LIMIT]

    def _update_buttons(self):
        self.undo_btn.configure(
            state="normal" if self.undo_stack else "disabled")
        self.redo_btn.configure(
            state="normal" if self.redo_stack else "disabled")

    # ================= 撤销 / 重做 =================

    def _undo(self):
        if not self.undo_stack:
            return
        op, old, new = self.undo_stack.pop()
        if op == "set":
            if old is None:
                self.overrides.remove_at(new.t)
            else:
                self.overrides.set(old.t, old.shape, old.hold)
            self.redo_stack.append(("set", old, new))
        elif op == "remove":
            self.overrides.set(old.t, old.shape, old.hold)
            self.redo_stack.append(("remove", old, None))
        elif op == "clear_all":
            self.overrides.restore(old)
            self.redo_stack.append(("clear_all", old, None))
        self._sync_after_undo_redo()

    def _redo(self):
        if not self.redo_stack:
            return
        op, old, new = self.redo_stack.pop()
        if op == "set":
            self.overrides.set(new.t, new.shape, new.hold)
            self.undo_stack.append(("set", old, new))
        elif op == "remove":
            self.overrides.remove_at(old.t, self.base_timeline, self.fps)
            self.undo_stack.append(("remove", old, None))
        elif op == "clear_all":
            self.overrides.clear()
            self.undo_stack.append(("clear_all", old, None))
        self._sync_after_undo_redo()

    def _sync_after_undo_redo(self):
        self.effective = self.overrides.splice(self.base_timeline, self.fps)
        self._update_buttons()
        self._render_frame()
        self.app._save_settings()

    # ================= 工程文件 =================

    def _default_project_path(self) -> str:
        base = self.app.spec.get("midi") or self.app.spec.get("audio") or "project"
        return str(Path(base).with_suffix("")) + ".lipsync_project.json"

    def _save_project(self):
        p = filedialog.asksaveasfilename(
            parent=self.winfo_toplevel(),
            title="保存工程文件（素材 + 全部参数 + 帧覆盖）",
            initialfile=Path(self._default_project_path()).name,
            defaultextension=".json",
            filetypes=[("对口型工程", "*.lipsync_project.json"), ("JSON", "*.json")])
        if not p:
            return
        data = {
            "version": 1,
            "spec": {k: self.app.spec.get(k) for k in
                     ("character", "mouth", "midi", "audio", "eyes",
                      "mode", "full_shapes", "closed_eye_shapes",
                      "custom_shapes")},
            "advanced": {k: v.get() for k, v in self.app.adv_vars.items()},
            "language": self.app.language.get(),
            "format": self.app.format.get(),
            "fps": self.fps,
            "frame_overrides": self.overrides.to_json(),
        }
        Path(p).write_text(json.dumps(data, ensure_ascii=False, indent=2),
                           encoding="utf-8")
        self.app.status_var.set("工程已保存：" + p)

    def _load_project(self):
        p = filedialog.askopenfilename(
            parent=self.winfo_toplevel(), title="打开工程文件",
            filetypes=[("对口型工程", "*.lipsync_project.json"), ("JSON", "*.json")])
        if not p:
            return
        try:
            data = json.loads(Path(p).read_text(encoding="utf-8"))
            spec = data.get("spec") or {}
            for k in ("character", "mouth", "midi", "audio", "eyes"):
                v = spec.get(k)
                if v and Path(v).exists():
                    self.app.spec[k] = v
                    if not (k == "mouth" and self.app.spec.get("mode") == "swap"):
                        self.app.vars[k].set(Path(v).name)
            if spec.get("mode") in ("overlay", "swap"):
                self.app.spec["mode"] = spec["mode"]
            for k in ("full_shapes", "closed_eye_shapes", "custom_shapes"):
                mp = spec.get(k)
                if isinstance(mp, dict):
                    self.app.spec[k] = {s: q for s, q in mp.items()
                                        if Path(q).exists()} or None
            cs = self.app.spec.get("custom_shapes") or {}
            self.app.custom_shapes_var.set(f"{len(cs)} 个" if cs else "0 个")
            for k, v in (data.get("advanced") or {}).items():
                if k in self.app.adv_vars:
                    try:
                        self.app.adv_vars[k].set(v)
                    except tk.TclError:
                        pass
            if data.get("language") in ("auto", "zh", "ja", "en"):
                self.app.language.set(data["language"])
            self.app._refresh_mouth_status()
            self.app._auto_output()
            # 覆盖表暂存，素材重载完成后挂上
            self._pending_overrides = data.get("frame_overrides") or []
            self.app._maybe_prepare_embedded(force=True)
            self.app.status_var.set("工程已加载：" + p)
        except Exception as exc:
            messagebox.showerror("加载失败", str(exc), parent=self.winfo_toplevel())

    def apply_pending_overrides(self):
        """素材重载完成后，恢复工程文件里的覆盖表。"""
        pending = getattr(self, "_pending_overrides", None)
        if pending is None:
            return
        self._pending_overrides = None
        self.overrides = OverrideTable.from_json(pending)
        self.undo_stack.clear()
        self.redo_stack.clear()
        self._sync_after_undo_redo()

    # ================= 销毁 =================

    def shutdown(self):
        self.pause()
        try:
            self.player.close()
        except Exception:
            pass
        if self._after_id:
            try:
                self.after_cancel(self._after_id)
            except tk.TclError:
                pass
            self._after_id = None
