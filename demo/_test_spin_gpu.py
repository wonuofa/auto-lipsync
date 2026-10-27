import copy, math, os, sys
sys.path.insert(0, os.getcwd())
from PIL import Image, ImageChops
from lipsync.config import load_config
from lipsync.timeline import Timeline
from lipsync.renderer import Assets, plan_frame, compose_frame

tl = Timeline(intervals=[(0, 3.0, "A"), (3.0, 4.0, "closed"), (4.0, 7.0, "I")],
              default_shape="closed")
cfg0, _ = load_config("demo/config.demo.json")

from lipsync.gpu_renderer import GpuComposer

def cmp_frames(cfg, tag):
    a = Assets(cfg)
    comp = GpuComposer(cfg["canvas"]["width"], cfg["canvas"]["height"])
    for i in [0, 12, 22, 30, 45, 60, 75]:  # 0.75s/2.25s 是翻转点
        t = i / 30.0
        cpu_img = compose_frame(a, cfg, tl, t, [])
        bg, sprites = plan_frame(a, cfg, tl, t, [])
        raw = comp.draw(bg, sprites)
        gpu_img = Image.frombytes("RGBA", cpu_img.size, raw).transpose(
            Image.FLIP_TOP_BOTTOM)
        diff = ImageChops.difference(cpu_img, gpu_img)
        extrema = diff.getextrema()
        md = max(e[1] for e in extrema)
        # 差值区域
        bbox = diff.getbbox()
        fl = sprites[0][6] if sprites else None
        print(f"{tag} t={t:.2f} flip={fl} maxdiff={md} bbox={bbox}")
    comp.release()

# 基线：不开陀螺
c = copy.deepcopy(cfg0)
c["character"]["breath"] = {"enabled": False}
c["character"]["speech_bounce"] = {"enabled": False}
cmp_frames(c, "无陀螺")

# 开陀螺
c2 = copy.deepcopy(cfg0)
c2["character"]["breath"] = {"enabled": False}
c2["character"]["speech_bounce"] = {"enabled": False}
c2["character"]["spin"] = {"enabled": True, "period": 3.0}
cmp_frames(c2, "陀螺开")
