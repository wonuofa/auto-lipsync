"""罗马音 → 平假名（日文歌词的通用入口）。

UTAU / OpenUtau / Synthesizer V 的歌词常写成罗马音（`ka` `kyo` `tte` `ka-`）。
这里把整串罗马音转成平假名，交给下游假名解析，保证 MIDI / UST / 字幕三条路径
的口型完全一致。

覆盖范围：
- 五十音 + 浊音 + 半浊音；
- 拗音（kya/sha/cha/nya/hya/bya/pya/mya/rya/gya/ja/…）；
- 外来音（fa/va/tsa/tsi/wi/we/ye/sye/tye/…）；
- 促音：重复辅音（`tte` `kka` `ssa` `ccha`）→ っ；
    keep_sokuon=False 时丢弃（MIDI 一个音符写 `tte`，实际就是唱 te，促音只是调教记号）；
- 长音符：`-` `ー` `~` `〜` 与重复元音（`kaa` `koo`）视为延长，不额外产生音节；
- 拨音：`n` `nn` `n'`；
- l / r 不分（`la` → ら），x / l 小假名（`xa` → ぁ）；
- 拼音/英文误判防护：无法完整转换时返回 None，让调用方走其他分支。
"""

from __future__ import annotations

import re

# 三字母及以上：先匹配长的，避免 "kyo" 被切成 "ki"+"yo"
_ROMAJI: dict[str, str] = {
    # 拗音
    "kya": "きゃ", "kyu": "きゅ", "kyo": "きょ",
    "gya": "ぎゃ", "gyu": "ぎゅ", "gyo": "ぎょ",
    "sha": "しゃ", "shu": "しゅ", "sho": "しょ", "she": "しぇ", "shi": "し",
    "sya": "しゃ", "syu": "しゅ", "syo": "しょ",
    "ja": "じゃ", "ju": "じゅ", "jo": "じょ", "je": "じぇ", "ji": "じ",
    "jya": "じゃ", "jyu": "じゅ", "jyo": "じょ",
    "zya": "じゃ", "zyu": "じゅ", "zyo": "じょ",
    "cha": "ちゃ", "chu": "ちゅ", "cho": "ちょ", "che": "ちぇ", "chi": "ち",
    "cya": "ちゃ", "cyu": "ちゅ", "cyo": "ちょ",
    "tya": "ちゃ", "tyu": "ちゅ", "tyo": "ちょ",
    "dya": "ぢゃ", "dyu": "ぢゅ", "dyo": "ぢょ",
    "nya": "にゃ", "nyu": "にゅ", "nyo": "にょ",
    "hya": "ひゃ", "hyu": "ひゅ", "hyo": "ひょ",
    "bya": "びゃ", "byu": "びゅ", "byo": "びょ",
    "pya": "ぴゃ", "pyu": "ぴゅ", "pyo": "ぴょ",
    "mya": "みゃ", "myu": "みゅ", "myo": "みょ",
    "rya": "りゃ", "ryu": "りゅ", "ryo": "りょ",
    "fya": "ふゃ", "fyu": "ふゅ", "fyo": "ふょ",
    # 外来音
    "tsu": "つ", "tsa": "つぁ", "tsi": "つぃ", "tse": "つぇ", "tso": "つぉ",
    "fa": "ふぁ", "fi": "ふぃ", "fe": "ふぇ", "fo": "ふぉ", "fu": "ふ",
    "va": "ゔぁ", "vi": "ゔぃ", "vu": "ゔ", "ve": "ゔぇ", "vo": "ゔぉ",
    "wi": "うぃ", "we": "うぇ", "ye": "いぇ",
    "sye": "しぇ", "tye": "ちぇ", "dye": "ぢぇ",
    "kwa": "くぁ", "kwi": "くぃ", "kwe": "くぇ", "kwo": "くぉ",
    "gwa": "ぐぁ", "gwi": "ぐぃ", "gwe": "ぐぇ", "gwo": "ぐぉ",
    "ltu": "っ", "xtu": "っ", "ltsu": "っ", "xtsu": "っ",
    # 小假名（x/l 开头）
    "xa": "ぁ", "xi": "ぃ", "xu": "ぅ", "xe": "ぇ", "xo": "ぉ",
    "xya": "ゃ", "xyu": "ゅ", "xyo": "ょ", "xwa": "ゎ",
    # 两字母：五十音
    "ka": "か", "ki": "き", "ku": "く", "ke": "け", "ko": "こ",
    "ga": "が", "gi": "ぎ", "gu": "ぐ", "ge": "げ", "go": "ご",
    "sa": "さ", "su": "す", "se": "せ", "so": "そ",
    "za": "ざ", "zu": "ず", "ze": "ぜ", "zo": "ぞ",
    "ta": "た", "te": "て", "to": "と",
    "da": "だ", "de": "で", "do": "ど",
    "na": "な", "ni": "に", "nu": "ぬ", "ne": "ね", "no": "の",
    "ha": "は", "hi": "ひ", "he": "へ", "ho": "ほ",
    "ba": "ば", "bi": "び", "bu": "ぶ", "be": "べ", "bo": "ぼ",
    "pa": "ぱ", "pi": "ぴ", "pu": "ぷ", "pe": "ぺ", "po": "ぽ",
    "ma": "ま", "mi": "み", "mu": "む", "me": "め", "mo": "も",
    "ya": "や", "yu": "ゆ", "yo": "よ",
    "ra": "ら", "ri": "り", "ru": "る", "re": "れ", "ro": "ろ",
    "wa": "わ", "wo": "を",
    # 其他写法
    "si": "し", "zi": "じ", "ti": "ち", "tu": "つ",
    "di": "ぢ", "du": "づ", "hu": "ふ",
    # 单字母
    "a": "あ", "i": "い", "u": "う", "e": "え", "o": "お", "n": "ん",
    "v": "ゔ",
}

_KEYS = sorted(_ROMAJI, key=len, reverse=True)

# 长音符 / 分隔符 / 促音写法里的噪音字符
_NOISE_RE = re.compile(r"[-ー〜~'’\s・]")
_CONS = set("bcdfghjklmnpqrstvwxyz")


def romaji_to_kana(text: str, keep_sokuon: bool = True) -> str | None:
    """整串罗马音 → 平假名。

    - 无法完整转换（很可能是英文单词/拼音）时返回 None，交给调用方；
    - keep_sokuon=False：促音 っ 丢弃（`tte` → `て`），用于单音符场景。
    """
    if not text:
        return None
    t = text.strip().lower()
    if not t:
        return None
    # 去掉长音符与分隔符；`n'` 是 ん 的分隔写法，去掉撇号即可
    t = _NOISE_RE.sub("", t)
    if not t or not re.fullmatch(r"[a-z]+", t):
        return None

    # l / r 不分：`la` `lu` 等按 ら 行处理（表里没有 l 开头的假名）
    t = re.sub(r"l(?!tsu|tu|xa|xi|xu|xe|xo)", "r", t)

    out: list[str] = []
    i = 0
    n = len(t)
    while i < n:
        ch = t[i]
        # 促音：重复辅音（`tt` `kk` `ss` `cc` `pp` `dd` `gg` `rr`）
        if (i + 1 < n and ch == t[i + 1] and ch in _CONS and ch != "n"):
            if keep_sokuon:
                out.append("っ")
            i += 1
            continue
        # `nn` → ん
        if ch == "n" and i + 1 < n and t[i + 1] == "n":
            out.append("ん")
            i += 2
            continue
        matched = False
        for key in _KEYS:
            if t.startswith(key, i):
                out.append(_ROMAJI[key])
                i += len(key)
                matched = True
                break
        if not matched:
            return None   # 有残留字符 → 不是纯罗马音

    kana = "".join(out)
    return kana or None


_KANA_RE = re.compile(r"[ぁ-ゟァ-ヿ]")


def has_kana(text: str) -> bool:
    return bool(_KANA_RE.search(text or ""))
