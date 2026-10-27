import subprocess, os
import imageio_ffmpeg
FF = imageio_ffmpeg.get_ffmpeg_exe()
MP3 = r"C:\Users\wonuofa\Desktop\末日论者\東京真中 - ドゥーマー.mp3"

for W, H in [(400, 300), (480, 480)]:
    for codec_args, tag in [
        (["-c:v", "qtrle", "-pix_fmt", "argb"], "qtrle"),
        (["-c:v", "prores_ks", "-profile:v", "4444", "-pix_fmt", "yuva444p10le"], "prores"),
    ]:
        out = f"test_small_{W}x{H}_{tag}.mov"
        cmd = [FF, "-y", "-loglevel", "info", "-f", "rawvideo", "-pix_fmt", "rgba",
               "-s", f"{W}x{H}", "-framerate", "30", "-i", "pipe:0",
               "-i", MP3] + codec_args + ["-r", "30", "-c:a", "aac",
               "-shortest", out]
        p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
        frame = b"\x80\x40\x20\xff" * (W * H)
        werr = None
        try:
            for i in range(90):
                p.stdin.write(frame)
            p.stdin.close()
        except OSError as e:
            werr = e
        err = p.stderr.read().decode("utf-8", errors="replace")
        rc = p.wait()
        stream_map = [l.strip() for l in err.splitlines() if "Stream mapping" in l or "pipe:0" in l and "Stream" in l]
        print(f"{W}x{H} {tag} | 写入报错: {werr} | rc = {rc}")
        for l in err.splitlines():
            if "Stream #" in l and ("->" in l or "map" in l.lower()):
                print("   ", l.strip())
        if os.path.exists(out):
            os.remove(out)
