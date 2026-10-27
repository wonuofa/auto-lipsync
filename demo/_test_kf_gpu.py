import copy, os, sys
sys.path.insert(0, os.getcwd())
from PIL import Image, ImageChops
from lipsync.config import load_config
from lipsync.timeline import Timeline
from lipsync.renderer import Assets, plan_frame, compose_frame

tl = Timeline(intervals=[(0, 1, "closed"), (1, 5, "A"), (5, 6, "closed")],
              default_shape="closed")
cfg0, _ = load_config("demo/config.demo.json")

def mk(kf=False, pulse=False):
    c = copy.deepcopy(cfg0)
    c["character"]["breath"] = {"enabled": True, "scale": 0.006, "period": 3.2,
                                "ground": True, "min_gap": 1.0}
    c["character"]["speech_bounce"]["enabled"] = True
    c["character"]["spin"] = {"enabled": False}
    if kf:
        c["character"]["keyframe"] = {"enabled": True, "period": 2.0,
                                      "ease": "ease_in_out", "amp": 1.0,
                                      "a": [30.0, -20.0, 1.1, 0.95],
                                      "b": [-20.0, 10.0, 0.9, 1.05]}
    if pulse:
        c["character"]["audio_pulse"] = {"enabled": True, "gain": 1.2,
                                         "_env": [abs((i % 20) - 10) / 10
                                                  for i in range(600)],
                                         "_hop": 0.01, "_mean": 0.5}
    return c

from lipsync.gpu_renderer import GpuComposer

def ratio_gt60(d):
    h = d.convert("L").histogram()
    return sum(h[61:]) / sum(h)

for tag, c in [("kf", mk(kf=True)), ("pulse", mk(pulse=True)),
               ("kf+pulse", mk(kf=True, pulse=True)),
               ("全关(回归)", mk())]:
    a = Assets(c)
    comp = GpuComposer(c["canvas"]["width"], c["canvas"]["height"])
    worst = 0.0
    for i in range(0, 150, 15):
        t = i / 30.0
        cpu_img = compose_frame(a, c, tl, t, [])
        bg, sprites = plan_frame(a, c, tl, t, [])
        raw = comp.draw(bg, sprites)
        gpu_img = Image.frombytes("RGBA", cpu_img.size, raw).transpose(
            Image.FLIP_TOP_BOTTOM)
        worst = max(worst, ratio_gt60(ImageChops.difference(cpu_img, gpu_img)))
    comp.release()
    print(f"{tag}: >60灰度像素占比 {worst*100:.3f}%（<0.1% 为无肉眼差异）")
    assert worst < 0.002, (tag, worst)
print("GPU_CONSISTENCY_OK")
