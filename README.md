# 自动对口型动画生成器（Auto Lip-Sync）

输入 **MIDI（或音频）+ 人物立绘 PNG + 口型素材 PNG + 歌词**，脚本自动生成逐帧对口型动画，
支持中文 / 日文 / 英文，输出 **MP4 / GIF / 透明 WebM / PNG 帧序列**。

适合 Vocaloid / 术力口、虚拟主播、动态漫等"立绘 + 口型贴图"工作流，省去逐帧 K 嘴型的工作。

---

## 最快上手：图形界面（推荐，3 步）

**第 1 步：双击 `启动器.bat`**，打开"自动对口型动画生成器"窗口。

**第 2 步：把素材按固定名字放进同一个文件夹。** 支持两种素材组织方式，自动识别：

**方式 A：整图切换（推荐，不用标定位置）** —— 基础立绘自带闭嘴，每个口型是一张同尺寸的完整立绘：

```
我的项目/
├─ character.png        基础立绘（闭嘴，自带嘴巴）
├─ character_a.png      A 口型完整立绘
├─ character_i.png      I / U / E / O 同理（character_u.png ...）
├─ song.mid             MIDI 文件（文件名随意，.mid/.midi）
├─ song.wav             【可选】音频（.wav/.mp3/.m4a/.flac/.ogg）
├─ lyrics.txt           【可选】歌词（仅命令行 --lyrics 用；图形界面已移除该路径，歌词由 MIDI/UST 自带）
└─ eyes_closed.png      【可选】闭眼素材（与立绘同尺寸，自动眨眼）
```

缺哪个口型立绘就自动用基础立绘（闭嘴）顶上；也可以加 `character_f.png`、`character_th.png`、`character_l.png`。

**也可以直接用中文标签命名，不用改成 character：**

```
miku/
├─ miku睁眼闭嘴.png        基础立绘
├─ miku睁眼张嘴a.png       元音：张嘴a / 张嘴i / 张嘴u / 张嘴e / 张嘴o
├─ miku闭眼闭嘴.png        【可选】闭眼立绘，眨眼时自动切换
└─ miku闭眼张嘴a.png       闭眼+各元音（有多少用多少，缺了自动用闭眼闭嘴）
```

规则：文件名里带 `睁眼/闭眼`、`闭嘴`、`张嘴` + 元音字母即可，下划线可有可无。
只有一张通用张嘴图也行（如 `重音teto睁眼张嘴.png`），会自动当作所有元音的通用口型。
也可以在"人物立绘"那行点"选择…"选中**任意一张**，程序会自动把同组其他立绘全部识别出来。

**方式 B：贴嘴模式** —— 立绘不画嘴巴，另备嘴巴贴图（第一次需要点一下嘴巴位置）：

```
我的项目/
├─ character.png        人物立绘（不画嘴巴）
├─ mouth/               固定 6 个文件名：
│   └─ a.png  i.png  u.png  e.png  o.png  closed.png
└─ ...（song.mid / song.wav / lyrics.txt / eyes_closed.png 同上）
```

点窗口里的 **"选择整个项目文件夹"**，素材一次全部载入（也可以逐个点"选择…"，
或直接把文件 / 文件夹**拖进窗口**）。

**第 3 步：点"开始生成"。**
贴嘴模式第一次使用某个立绘时，会弹出窗口让你在立绘上**点一下嘴巴的位置**，结果自动记住，以后不用再点；
整图切换模式没有这一步，直接出片。
生成完成后点"打开输出文件夹"即可拿到 MP4（也可在窗口里切换输出 GIF / 透明 WebM / 透明 MOV）。

**设置自动记忆**：关闭窗口时自动保存当前选择的素材路径、语言、输出格式和全部高级参数到程序目录的 `.lipsync_gui.json`，下次打开自动恢复（文件已不在的素材会自动跳过）。

**预览与校验（不用离开窗口）：**

- **效果预设**：新手一键套用（内置"唱歌弹跳通用参数（推荐）/ 静态立绘 / 活力弹跳 / 轻柔氛围"），也可以把当前参数"存为预设"、导入/删除用户预设（存于 presets.user.json）；
- **高级参数折叠**：默认收起，点一下展开全部参数（进阶用），折叠状态会被记住；
- **内嵌时间轴编辑**：右侧面板常驻——选好素材后自动加载，可播放（音频同步）、拖动定位、逐帧步进，任意一帧可**强制指定口型**（仅此一帧 / 保持到下次口型变化），支持撤销重做、覆盖跳转、保存/打开工程文件（素材+参数+帧覆盖）；改左侧任何参数都会自动重建预览且**不丢覆盖**；**弹跳/呼吸/眨眼/缩放等动画效果与最终渲染完全一致**；
- **无乐谱时自动进入演示模式**：口型循环播放（A/I/U/E/O/闭嘴…），口型按钮变成"定格"，用来在选好乐谱前调动画参数；
- **自定义口型**：主界面"自定义口型…"管理——任意命名（如"微笑"/"wink"）+ 选图，添加后出现在时间轴的覆盖按钮里，随工程文件保存；整图切换模式要求与立绘同尺寸；
- **快速预览（低画质）**：半尺寸、12fps 先跑一遍，完成后自动弹出预览窗口，比正式渲染快很多，适合先确认口型节奏；
- **预览成片**：正式成片生成后点它，在窗口内直接播放（播放 / 暂停、拖动进度条、循环），音频会一起播放；
- 选了音频文件时，音频会直接合成进产出的 MP4（H.264 + AAC），文件自带声音，方便直接校验；
- "高级参数"分两组：**画面与动作**（帧率、口型/立绘缩放、立绘位置偏移、背景色、呼吸、说话弹跳）和**口型时序与眨眼**（声母/滑音短帧、韵尾收口、间隙阈值、最短片段、眨眼间隔/时长、结尾留白），改完点开始即生效；呼吸与说话弹跳是**互相独立的开关**，默认都关闭。

**说话弹跳（Q 弹）**：勾选"启用说话弹跳"后，只要人物在发音，整张立绘就会持续平滑地上下弹动，可带纵向挤压拉伸。参数：弹跳幅度（像素）、弹跳频率（Hz）、长句收敛（0=全程弹，越大越早停）、挤压幅度（0 关闭）。再勾"双脚固定在地面"则脚不动——垂直弹跳自动转换为拉伸，只有上半身动，适合"站在地上唱歌"的感觉。

> 想先看效果：运行 `run_demo.bat` 生成演示素材。整图切换示例项目是 `demo/flat_swap/`，贴嘴示例是 `demo/flat_project/`，在图形界面里"选择整个项目文件夹"指向它们即可。

---

## 一、工作原理

```mermaid
flowchart LR
    A[MIDI / UST / 字幕 / 音频<br/>立绘 + 口型PNG + 歌词] --> B[时间提取]
    B --> B0[UST/USTX: 音符段<br/>+ Tempo/tempos 变速]
    B --> B1[MIDI: 歌词Meta事件<br/>+ 音符起止 + tempo]
    B --> B3[SRT/VTT/LRC 字幕歌词:<br/>条目标记时间]
    B --> B2[音频: WhisperX<br/>识别 + 强制对齐]
    B0 --> C[文字→发音 G2P]
    B1 --> C[文字→发音 G2P]
    B3 --> C
    B2 --> C
    C --> C1[中文 pypinyin<br/>声母/韵母]
    C --> C2[日文 pykakasi<br/>假名逐拍]
    C --> C3[英文 CMU词典<br/>ARPAbet音素]
    C1 --> D[发音→口型]
    C2 --> D
    C3 --> D
    D --> E[关键帧时间轴<br/>闭口短帧+元音主体+韵尾收口]
    E --> F[Pillow逐帧合成<br/>呼吸/浮动/眨眼]
    F --> G[MP4 / GIF / WebM / 帧序列]
```

**一个音符内部的口型节奏**：

| 阶段 | 触发条件 | 口型 | 时长 |
|---|---|---|---|
| 声母短帧 | b / p / m | 闭口 | ~70ms |
| | f / v、th、l / r | F / TH / L（无素材自动回退） | ~70ms |
| | w / y 半元音 | U / I | ~90ms |
| 元音主体 | 韵母 / 假名元音 / 英文元音 | A I U E O | 音符大部分时长（双元音自动切两个口型） |
| 韵尾收口 | n / ng、日文ん | 闭口 | ~100ms |
| 音符间隙 | 停顿 > 60ms | 默认口型（闭口） | 实际间隙 |

---

## 二、安装

需要 Windows + Python（已在 Python 3.14 验证；音频模式建议 3.10–3.12）。

```bat
cd 自动配口型
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
```

脚本通过 `imageio-ffmpeg` 自带 ffmpeg，**无需单独安装 ffmpeg**。

渲染默认为纯 CPU：帧合成走 Pillow（口型/立绘缩放结果有缓存），帧数据经管道直推 ffmpeg（不落临时文件），H.264 用 `veryfast` 预设——同一段 8 秒 720p 演示片约 2 秒即可渲完。

**GPU 渲染（可选，仅 MP4）**：`pip install moderngl` 后，界面勾选"GPU 渲染"或 CLI 加 `--gpu`，走 OpenGL 合成 + 显卡硬编（自动探测 NVENC/QSV/AMF），失败自动回退 CPU。注意：这类 2D 贴图合成场景每帧都要把画面从显存读回内存交给 ffmpeg，**720p/1080p 下速度与 CPU 管线基本持平**，主要价值是给未来 4K 或更复杂特效留的通道；日常用 CPU 即可。

---

## 三、一键演示

```bat
run_demo.bat
```

或手动执行：

```bat
rem 首次先运行，生成演示立绘/口型/MIDI/音频
.venv\Scripts\python.exe tools_make_demo.py

rem 日文（MIDI + 音频 → 带声音的 MP4）
.venv\Scripts\python.exe -m lipsync --config demo/config.demo.json --midi demo/demo_jp.mid --audio demo/demo_jp.wav -o demo/out_jp.mp4

rem 中文 / 英文（MIDI → MP4）
.venv\Scripts\python.exe -m lipsync --config demo/config.demo.json --midi demo/demo_zh.mid -o demo/out_zh.mp4
.venv\Scripts\python.exe -m lipsync --config demo/config.demo.json --midi demo/demo_en.mid -o demo/out_en.mp4
```

---

## 四、用自己的素材（标准流程）

### 1. 准备素材，建议目录

```
myproject/
├─ config.json              # 复制 config.example.json 修改
├─ assets/
│  ├─ character.png         # 人物立绘（建议不画嘴巴）
│  ├─ eyes_closed.png       # 可选：闭眼叠加素材
│  └─ mouth/
│     ├─ a.png  i.png  u.png  e.png  o.png
│     └─ closed.png         # 至少这 6 个口型
```

**六个基础口型的含义**（与 MMD / Vocaloid 惯例一致）：

| 口型 | 发音 | 视觉 |
|---|---|---|
| A | a、中文 an/ang、英文 hot/eye | 嘴大张 |
| I | i、日文 い、英文 see/day | 横向扁、露齿 |
| U | u、日文 う、英文 too/how | 嘴唇噘起收圆 |
| E | e、ei/en、英文 bed/hello | 中等张开 |
| O | o、ou/ong、英文 oh/go | 纵向圆洞 |
| closed | 闭嘴、ん、n/ng 韵尾 | 嘴闭合 |

文件名/键名可以自定义，在 `config.json` 的 `mouth.shapes` 里映射即可。
英文歌如果有 **F（f/v）、TH（咬舌）、L（l/r）** 的额外素材，加进 `shapes` 会自动启用；
没有也没关系，自动回退到最接近的基础口型。

### 2. 确定嘴巴贴在立绘的什么位置（锚点）

```bat
.venv\Scripts\python.exe tools_pick_anchor.py --config myproject/config.json
```

在弹出的立绘窗口点击嘴巴应在的位置，控制台会输出 `anchor_x / anchor_y`，粘贴进 config。
闭眼素材的中心用 `--target eyes` 选取。

### 3. 准备 MIDI（推荐路径）

- Vocaloid / SV / P 类编辑器：**导出标准 MIDI**（文件 → 导出 → MIDI）。
  每个音符自带歌词事件，时间与编辑器完全一致。
- MIDI 里没带歌词也没关系：准备歌词文本文件，用 `--lyrics` 按顺序配对音符。

歌词文本（`lyrics.txt`，UTF-8 编码）：可以一个音符一行 / 用空格分隔，也可以直接粘贴整段：

```
你好 世界
```

- 中文：每个汉字自动算一个单位；
- 日文：自动转假名，每个假名（含拗音、ん）一拍；
- 英文：按空格分词，连字符 `-` 分隔音节块；
- 中日英混排（哪怕在同一个词 / 同一行里）也能逐段正确切分，auto 模式按文字体系自动分段；
- `-` 单独成词 = 延音（保持上一个口型），`br` = 换气（闭口）。

### 4. 运行

```bat
rem MIDI 自带歌词
.venv\Scripts\python.exe -m lipsync --config myproject/config.json --midi song.mid --audio song.wav -o out.mp4

rem MIDI 不带歌词 → 用歌词文件
.venv\Scripts\python.exe -m lipsync --config myproject/config.json --midi song.mid --lyrics lyrics.txt -o out.mp4
```

`--audio` 可选：提供人声音频（wav/mp3 等），会混入视频并以音频时长为准；
不提供则输出无声视频，时长跟随 MIDI。MIDI 本身不含声音，需要你自己导出渲染音频。

调试时可加 `--dump-timeline timeline.json` 查看每个口型片段的时间。

---

## 五、只有音频、没有 MIDI（可选模式）

需要额外安装 WhisperX（依赖 torch，建议 Python 3.10–3.12）：

```bat
.venv\Scripts\python.exe -m pip install whisperx
.venv\Scripts\python.exe -m lipsync --config myproject/config.json --audio vocal.mp3 --lyrics lyrics.txt -o out.mp4
```

脚本会识别中/日/英歌词并强制对齐：中文/日文取字符级时间戳，英文取单词级时间戳；
提供歌词时按顺序匹配，不提供则直接使用识别结果。注意这是 ASR 结果，精度不如 MIDI 路径。

---

## 六、输出格式

| `-o` 参数 | 输出 | 说明 |
|---|---|---|
| `out.mp4` | H.264 MP4 | 默认，兼容性最好；**格式本身不支持透明** |
| `out.mov` | QuickTime RLE / ProRes 4444 MOV | **透明视频（带 Alpha）**，剪映/PR/AE/FCP 通用；`video.mov_codec: "qtrle"`（默认）体积小编码快，2D 立绘动画约 0.5MB/秒；`"prores"` 兼容性最佳但体积大（约 5MB/秒）。需把背景设为"透明" |
| `out.webm` | VP9 WebM | **注意：内置的 imageio-ffmpeg（gyan 构建）编码 VP9 时会丢失 Alpha**，且编码慢；需要透明请用 MOV |
| `out.gif` | GIF 动图 | 方便预览，不支持音频 |
| `frames/` | PNG 帧序列 | 便于再导入剪辑软件精修 |

其他常用参数：`--fps 60`、`--size 1920x1080`、`--language zh/ja/en`。

---

## 七、配置项说明（config.json）

| 配置 | 说明 |
|---|---|
| `language` | `auto` 自动识别 / `zh` / `ja` / `en`（纯汉字的日文歌词建议手动设 `ja`） |
| `fps` | 帧率 |
| `canvas.width/height/background` | 画布尺寸与背景色 RGBA；`background: null` 为透明 |
| `character.x/y` | 立绘中心在画布上的位置 |
| `character.scale` | 立绘缩放 |
| `character.breath` | 呼吸缩放（独立开关）：enabled / scale（幅度）/ period（周期秒）/ ground（true=呼吸时双脚固定） |
| `character.speech_bounce` | 说话弹跳（独立开关）：enabled / amplitude_y（像素）/ frequency（Hz）/ decay（0=全程弹）/ squash（挤压幅度）/ ground（true=双脚固定地面，弹跳转为拉伸） |
| `mouth.mode` | `overlay` 贴嘴模式（无嘴立绘+嘴巴贴图）/ `swap` 整图切换（每口型一张完整立绘，无需锚点） |
| `mouth.anchor_x/y` | 贴嘴模式下嘴巴贴图中心位置（用 tools_pick_anchor.py 获取；swap 模式不使用） |
| `mouth.scale` | 口型整体缩放 |
| `mouth.shapes` | 口型名 → PNG 路径 |
| `mouth.aliases` | 自定义命名/扩展口型 → 标准口型的别名映射 |
| `mouth.offsets` | 单个口型的额外像素偏移 `{"A": [0, 2]}` |
| `eyes.closed_path` | 闭眼素材路径（留空 `null` 不眨眼） |
| `eyes.blink_random` | 眨眼节奏：true=随机间隔且每次渲染都不同；false=固定间隔（取最小/最大间隔的中间值） |
| `eyes.blink_min/max_interval` | 眨眼间隔范围（秒），整段视频都会眨眼（不说话时也眨） |
| `eyes.blink_duration` | 单次眨眼时长 |
| `timing.consonant_lead` | 声母短帧时长（秒） |
| `timing.glide_lead` | w/y 半元音短帧时长 |
| `timing.coda_closure` | n/ng/ん 韵尾闭口时长 |
| `timing.gap_threshold` | 间隙超过该值才插闭口（否则连读保持） |
| `timing.min_segment` | 单口型最短时长，防止短音符上闪烁 |
| `timing.default_shape` | 无歌词/间隙时的默认口型（该口型必须有素材） |
| `timing.tail_seconds` | 视频结尾留白 |

---

## 八、文件清单

```
自动配口型/
├─ 启动器.bat           # 【推荐】双击打开图形界面
├─ gui.py               # 图形界面主程序（选文件/拖放 → 开始生成）
├─ lipsync/
│  ├─ cli.py            # 命令行入口（串联全流程）
│  ├─ config.py         # 配置加载/校验/口型回退
│  ├─ midi_parser.py    # MIDI 解析（歌词事件 + 音符 + tempo）
│  ├─ g2p.py            # 中/日/英 文字 → 发音（Mora）
│  ├─ visemes.py        # 发音 → 口型片段
│  ├─ timeline.py       # 口型关键帧时间轴
│  ├─ renderer.py       # 逐帧合成 + 视频编码
│  └─ audio_align.py    # 【可选】WhisperX 音频对齐
├─ tools_make_demo.py   # 生成演示素材
├─ tools_pick_anchor.py # 命令行交互选取嘴巴/眼睛锚点（GUI 已内置等价功能）
├─ config.example.json  # 配置模板（命令行方式使用）
├─ requirements.txt
├─ run_demo.bat
└─ demo/                # 演示素材与产物（flat_swap=整图切换示例，flat_project=贴嘴示例）
```

## 九、已知限制

1. 两种模式都是"切换式"（同 MMD 常见做法），不是变形插值；想要更细腻可增加过渡口型素材/立绘。整图切换要求各口型立绘与基础立绘尺寸完全一致。
2. MIDI 路径只认标准歌词 Meta 事件（类型 0x05）；日文汉字以 MIDI 里实际写入的文字为准。
3. 英文生造词 / 音节块在 CMU 词典查不到时走字母级启发式，会有警告，建议歌词尽量用完整单词或在 `mouth.aliases` 里补规则。
4. 纯音频模式的时间戳来自 ASR（WhisperX，需 Python 3.10~3.12 环境），**仅命令行提供**；图形界面会提示改用乐谱（MIDI/UST）或字幕/歌词文件（SRT/VTT/LRC）。命令行完成后会自动导出 `音频名.对齐.srt`，下次在图形界面直接选它即可复用。
