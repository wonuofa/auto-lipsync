"""G2P（Grapheme-to-Phoneme）：中 / 日 / 英 歌词文字 → 统一的发音结构。

输出单位是 Mora（拍），每个 Mora 描述：
- onset：声母/辅音的口型类别（见下方类别表）；
- vowels：元音口型序列（双元音会有多个，如 ai → [A, I]）；
- coda：韵尾类别（n / ng / ん → nasal，闭口处理）。

辅音口型类别：
- close    ：双唇闭合（b / p / m）
- nasal    ：鼻音（n / ng），视觉上收口
- F        ：唇齿音（f / v），需要 F 扩展口型
- TH       ：咬舌音（th），需要 TH 扩展口型
- L        ：舌位音（l / r），需要 L 扩展口型
- glide-I  ：y 类半元音，先呈 I 口型再滑入元音
- glide-U  ：w 类半元音，先呈 U 口型再滑入元音
- other    ：无明显口型特征的辅音（k / s / t / h ...），不改变嘴型
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

# 懒加载缓存：词典/模型构建很贵，全局各只建一次
_KKS = None        # pykakasi 实例
_CMUDICT = None    # cmudict 词典
_PINYIN_SYLLABLES = None  # 合法拼音音节集合（用于识别罗马音歌词）

# ============================================================================
# 数据结构
# ============================================================================


@dataclass
class Mora:
    """一拍 / 一个音节的发音描述。"""

    onset: str | None = None
    vowels: list[str] = field(default_factory=list)
    coda: str | None = None

    def is_silence(self) -> bool:
        """没有任何元音（如 ん / ng 独立成拍）→ 整拍闭口。"""
        return not self.vowels


# ============================================================================
# 中文：pypinyin
# ============================================================================

# 声母 → 口型类别
ZH_INITIALS = {
    "b": "close", "p": "close", "m": "close", "f": "F",
    "d": "other", "t": "other", "n": "nasal", "l": "L",
    "g": "other", "k": "other", "h": "other",
    "j": "other", "q": "other", "x": "other",
    "zh": "other", "ch": "other", "sh": "other", "r": "L",
    "z": "other", "c": "other", "s": "other",
    "y": "glide-I", "w": "glide-U",   # 罗马音拼音里的 y/w（如 yi/wan）
}

# 韵母（pypinyin FINALS，无声调，ü 写作 v）→ (元音口型序列, 是否带鼻音韵尾)
ZH_FINALS = {
    "a": (["A"], False),
    "o": (["O"], False),
    "e": (["E"], False),
    "i": (["I"], False),
    "u": (["U"], False),
    "v": (["I"], False),
    "ai": (["A", "I"], False),
    "ei": (["E", "I"], False),
    "ao": (["A", "O"], False),
    "ou": (["O", "U"], False),
    "an": (["A"], True),
    "en": (["E"], True),
    "in": (["I"], True),
    "un": (["U"], True),
    "vn": (["I"], True),
    "ang": (["A"], True),
    "eng": (["E"], True),
    "ing": (["I"], True),
    "ong": (["O"], True),
    "er": (["E"], False),
    "ia": (["I", "A"], False),
    "ie": (["I", "E"], False),
    "iao": (["I", "A", "O"], False),
    "iu": (["I", "O"], False),
    "ian": (["I", "A"], True),
    "iang": (["I", "A"], True),
    "iong": (["I", "O"], True),
    "ua": (["U", "A"], False),
    "uo": (["U", "O"], False),
    "uai": (["U", "A", "I"], False),
    "ui": (["U", "E", "I"], False),
    "uan": (["U", "A"], True),
    "uang": (["U", "A"], True),
    "ueng": (["U", "E"], True),
    "van": (["I", "A"], True),
    "ve": (["I", "E"], False),
    "io": (["I", "O"], False),
    "n": (["E"], True),
    "ng": (["E"], True),
}


def _zh_syllable(hanzi: str) -> Mora:
    """单个汉字 → Mora。"""
    from pypinyin import pinyin, Style

    initials = pinyin(hanzi, style=Style.INITIALS, strict=False, errors="ignore")
    finals = pinyin(hanzi, style=Style.FINALS, strict=False, errors="ignore")
    initial = initials[0][0] if initials and initials[0] else ""
    final = finals[0][0] if finals and finals[0] else ""

    onset = ZH_INITIALS.get(initial)
    if final in ZH_FINALS:
        vowels, nasal = ZH_FINALS[final]
    elif final:
        # 未收录韵母：按首字母猜一个相近元音
        vowels, nasal = [{"a": "A", "o": "O", "e": "E", "i": "I", "u": "U"}.get(final[0], "E")], False
    else:
        vowels, nasal = [], False
    coda = "nasal" if nasal else None
    return Mora(onset=onset, vowels=list(vowels), coda=coda)


# ============================================================================
# 日文：pykakasi 转平假名 + 五十音逐拍拆解
# ============================================================================

# 五十音：平假名 → (辅音类别, 元音口型)；'' 表示无辅音
_GOJUON_ROWS = [
    ("あいうえお", "", ["A", "I", "U", "E", "O"]),
    ("かきくけこ", "other", None),
    ("がぎぐげご", "other", None),
    ("さしすせそ", "other", None),
    ("ざじずぜぞ", "other", None),
    ("たちつてと", "other", None),
    ("だぢづでど", "other", None),
    ("なにぬねの", "nasal", None),
    ("はひふへほ", "other", None),  # ふ 单独覆盖为 F
    ("ばびぶべぼ", "close", None),
    ("ぱぴぷぺぽ", "close", None),
    ("まみむめも", "close", None),
    ("やゆよ", "glide-I", ["A", "U", "O"]),
    ("らりるれろ", "L", None),
    ("わゐゑを", "glide-U", ["A", "I", "E", "O"]),
]
JA_GOJUON: dict[str, tuple[str, str]] = {}
for chars, cls, vows in _GOJUON_ROWS:
    for i, ch in enumerate(chars):
        v = vows[i] if vows else ["A", "I", "U", "E", "O"][i]
        JA_GOJUON[ch] = (cls, v)
JA_GOJUON["ふ"] = ("F", "U")
JA_GOJUON["を"] = ("glide-U", "O")

# 拗音 / 小假名：小写假名 → 替换后的元音
JA_SMALL = {
    "ゃ": "A", "ゅ": "U", "ょ": "O",
    "ぁ": "A", "ぃ": "I", "ぅ": "U", "ぇ": "E", "ぉ": "O",
}

_KATAKANA_SPECIAL = {
    "ヴ": ("F", "U"),
    "ヷ": ("F", "A"), "ヸ": ("F", "I"), "ヹ": ("F", "E"), "ヺ": ("F", "O"),
}


def _to_hiragana(text: str) -> str:
    """片假名 → 平假名（pykakasi 之外的保险）。"""
    out = []
    for ch in text:
        if ch in _KATAKANA_SPECIAL:
            # 片假名特殊音节直接查表，转成平假名解析时用占位：交给 ja 解析器特判
            out.append(ch)
        elif "ァ" <= ch <= "ヶ":
            out.append(chr(ord(ch) - 0x60))
        else:
            out.append(ch)
    return "".join(out)


def _ja_convert(text: str) -> str:
    """汉字 / 假名混合 → 平假名读音。"""
    global _KKS
    try:
        import pykakasi
    except ImportError as exc:  # pragma: no cover
        raise ImportError("解析日文需要 pykakasi，请先 pip install pykakasi") from exc
    if _KKS is None:  # 词典加载很贵（~150ms），全局只建一次
        try:
            _KKS = pykakasi.kakasi()
        except AttributeError:  # 极旧版本
            _KKS = pykakasi()
    result = _KKS.convert(text)
    return "".join(item["hira"] for item in result)


def _ja_parse_morae(hira: str) -> list[Mora]:
    """平假名（可含少量片假名特殊字）→ Mora 列表。"""
    hira = _to_hiragana(hira)
    morae: list[Mora] = []
    geminate = False
    i = 0
    while i < len(hira):
        ch = hira[i]
        nxt = hira[i + 1] if i + 1 < len(hira) else ""

        if ch == "ん":
            morae.append(Mora(coda="nasal"))
            i += 1
            continue
        if ch == "っ":
            geminate = True
            i += 1
            continue
        if ch == "ー":
            if morae:
                morae.append(Mora(vowels=list(morae[-1].vowels)))
            i += 1
            continue

        cls, vowel = None, None
        if ch in JA_GOJUON:
            cls, vowel = JA_GOJUON[ch]
        elif ch in _KATAKANA_SPECIAL:
            cls, vowel = _KATAKANA_SPECIAL[ch]
        else:
            # 标点 / 无法识别字符，跳过
            i += 1
            continue

        # 小写假名（拗音 / 外来语）替换元音
        if nxt in JA_SMALL:
            vowel = JA_SMALL[nxt]
            i += 2
        else:
            i += 1

        onset = cls if cls else None
        if geminate:
            # 促音：双辅音。双唇音闭口，其余辅音无明显口型
            onset = "close" if cls == "close" else "other"
            geminate = False
        morae.append(Mora(onset=onset, vowels=[vowel]))

    return morae


# ============================================================================
# 英文：cmudict（ARPAbet）
# ============================================================================

# ARPAbet 元音 → 口型序列
EN_VOWELS = {
    "AA": ["A"], "AE": ["A"], "AH": ["E"], "AO": ["O"],
    "AW": ["A", "U"], "AY": ["A", "I"],
    "EH": ["E"], "ER": ["E"], "EY": ["E", "I"],
    "IH": ["I"], "IY": ["I"],
    "OW": ["O", "U"], "OY": ["O", "I"],
    "UH": ["U"], "UW": ["U"],
}

# ARPAbet 辅音 → 口型类别
EN_CONS = {
    "B": "close", "P": "close", "M": "close",
    "F": "F", "V": "F",
    "DH": "TH", "TH": "TH",
    "L": "L", "R": "L",
    "W": "glide-U", "Y": "glide-I",
    "N": "nasal", "NG": "nasal",
    "D": "other", "T": "other", "K": "other", "G": "other",
    "CH": "other", "JH": "other",
    "S": "other", "Z": "other", "SH": "other", "ZH": "other",
    "HH": "other",
}

_ARPABET_TOKEN = re.compile(r"^[A-Z]{1,2}[0-2]?$")


def _collapse_consonants(classes: list[str]) -> str | None:
    """一串辅音压缩成一个最有视觉特征的类别。"""
    if not classes:
        return None
    for preferred in ("close", "F", "TH", "L", "nasal", "glide-U", "glide-I"):
        if preferred in classes:
            return preferred
    return "other"


def _en_phonemes_to_morae(phonemes: list[str]) -> list[Mora]:
    """ARPAbet 音素序列 → Mora 列表（以元音为界分拍）。"""
    # 1) 以元音为界分组：groups[i] = [元音口型序列, 该元音之后的辅音类别]
    pending_onset: list[str] = []
    groups: list[tuple[list[str], list[str]]] = []
    for p in phonemes:
        base = p[:-1] if p[-1].isdigit() else p
        if base in EN_VOWELS:
            groups.append((list(EN_VOWELS[base]), []))
        else:
            cls = EN_CONS.get(base, "other")
            if groups:
                groups[-1][1].append(cls)
            else:
                pending_onset.append(cls)

    if not groups:
        return [Mora(onset=_collapse_consonants(pending_onset), vowels=[])]

    # 2) 相邻元音之间：上一组的最后一个辅音让给下一组做声母
    next_onsets: list[str | None] = [None] * len(groups)
    groups_mut = [[list(v), list(c)] for v, c in groups]
    for i in range(len(groups_mut) - 1):
        after = groups_mut[i][1]
        if after:
            next_onsets[i + 1] = after[-1]
            groups_mut[i][1] = after[:-1]

    # 3) 生成 Mora；只有鼻音/双唇音韵尾才在视觉上收口
    morae: list[Mora] = []
    for i, (vowels, after) in enumerate(groups_mut):
        onset = _collapse_consonants(pending_onset) if i == 0 else next_onsets[i]
        coda = _collapse_consonants(after)
        if coda not in ("nasal", "close"):
            coda = None
        morae.append(Mora(onset=onset, vowels=list(vowels), coda=coda))
    return morae


def _en_dict_morae(word: str) -> list[Mora] | None:
    """只在英文词典（cmudict）确实收录时才返回，用于挡住日文罗马音误吞英文词。

    长度 ≥ 4 才认：3 字母以内（te/ka/kyo/wo）优先按拼音或日文罗马音解释，
    否则 "kyo" 会被词典当成英文音节读成 OU，和日文的 O 不一致。
    """
    if len(word) < 4:
        return None
    try:
        import cmudict

        global _CMUDICT
        if _CMUDICT is None:
            _CMUDICT = cmudict.dict()
        phonemes = _CMUDICT.get(word.lower()) or _CMUDICT.get(word.upper())
        if phonemes:
            return _en_phonemes_to_morae(phonemes[0])
    except Exception:
        return None
    return None


def _ja_romaji_morae(word: str) -> list[Mora] | None:
    """日文罗马音 → Mora（"tte" "kka" "kyo" "ka-"）。

    促音在单音符里丢弃（`tte` 实际就是唱 te），长音符只作延长。
    无法完整识别时返回 None，交给英文兜底。
    """
    from .romaji import romaji_to_kana

    kana = romaji_to_kana(word, keep_sokuon=False)
    if not kana:
        return None
    return text_to_morae(kana, "ja")


def _en_word(word: str) -> list[Mora]:
    # Vocaloid 英文 MIDI 可能直接给 ARPAbet 音素记号
    if _ARPABET_TOKEN.match(word):
        base = word[:-1] if word[-1].isdigit() else word
        if base in EN_VOWELS or base in EN_CONS:
            return _en_phonemes_to_morae([word])

    try:
        import cmudict

        global _CMUDICT
        if _CMUDICT is None:  # 词典构建约 200ms，全局只建一次
            _CMUDICT = cmudict.dict()
        cd = _CMUDICT
        # 不同版本 cmudict 键的大小写不一致，兼容查找
        phonemes = cd.get(word.lower()) or cd.get(word.upper())
        if phonemes:
            return _en_phonemes_to_morae(phonemes[0])
    except ImportError:
        raise ImportError("解析英文需要 cmudict，请先 pip install cmudict")

    # 词典未收录（可能是歌词音节块或生造词）：字母级启发式兜底
    return _en_letters_heuristic(word)


def _en_letters_heuristic(word: str) -> list[Mora]:
    """OOV 兜底：按字母粗略推口型，保证动画不中断（准确度有限）。"""
    vowel_map = {"a": "A", "e": "E", "i": "I", "o": "O", "u": "U", "y": "I"}
    cons_map = {
        "b": "close", "p": "close", "m": "close",
        "f": "F", "v": "F",
        "l": "L", "r": "L",
        "w": "glide-U", "y": "glide-I",
        "n": "nasal",
    }
    groups: list[tuple[list[str], list[str]]] = []
    pending: list[str] = []
    chars = word.lower()
    for i, ch in enumerate(chars):
        if ch in vowel_map and not (ch == "e" and i == len(chars) - 1):
            groups.append(([vowel_map[ch]], []))
        elif ch.isalpha():
            cls = cons_map.get(ch, "other")
            if groups:
                groups[-1][1].append(cls)
            else:
                pending.append(cls)
    if not groups:
        return [Mora(onset=_collapse_consonants(pending), vowels=[])]

    groups_mut = [[list(v), list(c)] for v, c in groups]
    next_onsets: list[str | None] = [None] * len(groups_mut)
    for i in range(len(groups_mut) - 1):
        after = groups_mut[i][1]
        if after:
            next_onsets[i + 1] = after[-1]
            groups_mut[i][1] = after[:-1]

    morae: list[Mora] = []
    for i, (vowels, after) in enumerate(groups_mut):
        onset = _collapse_consonants(pending) if i == 0 else next_onsets[i]
        coda = _collapse_consonants(after)
        if coda not in ("nasal", "close"):
            coda = None
        morae.append(Mora(onset=onset, vowels=list(vowels), coda=coda))
    return morae


# ============================================================================
# 罗马音中文歌词（如 "shi" "de" "jiu"）：识别并直接按拼音解析
# ============================================================================

def _pinyin_syllable_set() -> frozenset:
    """所有合法的拼音音节（声母+韵母组合，含零声母）。"""
    global _PINYIN_SYLLABLES
    if _PINYIN_SYLLABLES is None:
        s = set()
        for ini in [""] + list(ZH_INITIALS.keys()):
            for fin in ZH_FINALS:
                s.add(ini + fin)
        s.update({"yo", "hmm", "hm", "m", "n", "ng"})  # 特殊零声母音节
        _PINYIN_SYLLABLES = frozenset(s)
    return _PINYIN_SYLLABLES


def _split_pinyin(text: str) -> list[str] | None:
    """尝试把纯拉丁字符串切分成拼音音节（最长匹配）；失败返回 None。"""
    t = re.sub(r"[0-9']", "", text.lower().strip())
    if not t or not t.isalpha():
        return None
    sylls = _pinyin_syllable_set()
    out: list[str] = []
    i, n = 0, len(t)
    while i < n:
        best = 0
        for ln in range(min(6, n - i), 0, -1):
            if t[i:i + ln] in sylls:
                best = ln
                break
        if not best:
            return None
        out.append(t[i:i + best])
        i += best
    return out


def _pinyin_to_mora(syll: str) -> Mora:
    """单个拼音音节（如 'shi'）→ Mora。"""
    ini = ""
    rest = syll
    for cand in ("zh", "ch", "sh"):
        if syll.startswith(cand):
            ini, rest = cand, syll[2:]
            break
    else:
        if syll and syll[0] in ZH_INITIALS and syll not in ZH_FINALS:
            ini, rest = syll[0], syll[1:]
    onset = ZH_INITIALS.get(ini) if ini else None
    if rest in ZH_FINALS:
        vowels, nasal = ZH_FINALS[rest]
    elif rest:
        vowels, nasal = [{"a": "A", "o": "O", "e": "E", "i": "I", "u": "U"}.get(rest[0], "E")], False
    else:
        vowels, nasal = [], False
    return Mora(onset=onset, vowels=list(vowels), coda="nasal" if nasal else None)


def looks_like_pinyin(text: str) -> bool:
    """整段纯拉丁文字能否完整切成拼音音节（供外部格式如 UST 判断歌词语言）。"""
    return _split_pinyin(text) is not None


def _romanized_zh_morae(text: str) -> list[Mora] | None:
    """如果整段文字能切成拼音音节，按中文解析；否则返回 None。"""
    parts = _split_pinyin(text)
    if not parts:
        return None
    return [_pinyin_to_mora(s) for s in parts]


# ============================================================================
# 语言识别与统一入口
# ============================================================================

def _is_hiragana(ch: str) -> bool:
    return "぀" <= ch <= "ゟ"


def _is_katakana(ch: str) -> bool:
    return "゠" <= ch <= "ヿ"


def _is_han(ch: str) -> bool:
    return "㐀" <= ch <= "䶵" or "一" <= ch <= "鿿"


def detect_language(text: str) -> str:
    """根据字符判断语言：假名→ja，汉字（无假名）→zh，拉丁字母→en。"""
    has_kana = any(_is_hiragana(ch) or _is_katakana(ch) for ch in text)
    if has_kana:
        return "ja"
    if any(_is_han(ch) for ch in text):
        return "zh"
    if re.search(r"[A-Za-z]", text):
        return "en"
    return "zh"


def _split_script_runs(text: str, radius: int = 4) -> list[tuple[str, str]]:
    """把混合文字按文字体系切成小段：(lang, segment)。

    汉字归属按"附近是否有假名"判定（前后 radius 个字符内）：
    靠近假名的汉字按日文处理（pykakasi），否则按中文。
    拉丁字母一律按英文分段。这样单个音符内中日英混排也能逐段正确解析。
    """
    n = len(text)

    def _kana_within(pos: int) -> bool:
        lo, hi = max(0, pos - radius), min(n, pos + radius + 1)
        return any(
            _is_hiragana(text[j]) or _is_katakana(text[j])
            for j in range(lo, hi)
        )

    def _char_lang(ch: str, pos: int) -> str:
        if _is_hiragana(ch) or _is_katakana(ch):
            return "ja"
        if _is_han(ch):
            return "ja" if _kana_within(pos) else "zh"
        if re.match(r"[A-Za-z]", ch):
            return "en"
        return "other"

    runs: list[tuple[str, str]] = []
    buf = ""
    lang = ""
    for i, ch in enumerate(text):
        cur = _char_lang(ch, i)
        if cur == "other":
            if buf:
                runs.append((lang, buf))
                buf, lang = "", ""
            continue
        if lang and cur != lang:
            runs.append((lang, buf))
            buf = ""
        lang = cur
        buf += ch
    if buf:
        runs.append((lang, buf))
    return runs


def text_to_morae(text: str, language: str = "auto") -> list[Mora]:
    """歌词文字 → Mora 列表（核心入口）。

    Args:
        text: 一个歌词单位（一个音符对应的字 / 假名 / 英文音节块）
        language: auto / zh / ja / en
    """
    text = text.strip()
    if not text:
        return []

    if language == "auto":
        # 混合文字：按文字体系逐段解析（每段再递归回本函数）
        runs = _split_script_runs(text)
        if not runs:
            return []
        out: list[Mora] = []
        for lang, seg in runs:
            out.extend(text_to_morae(seg, lang))
        return out

    morae: list[Mora] = []

    if language == "zh":
        # 连续汉字逐字；连续拉丁字母先按拼音罗马音解析（"shi"/"de"），不像拼音再走英文
        buf = ""
        for ch in text:
            if _is_han(ch):
                if buf:
                    morae.extend(_romanized_zh_morae(buf) or _en_word(buf))
                    buf = ""
                morae.append(_zh_syllable(ch))
            elif re.match(r"[A-Za-z']", ch):
                buf += ch
            else:
                if buf:
                    morae.extend(_romanized_zh_morae(buf) or _en_word(buf))
                    buf = ""
        if buf:
            morae.extend(_romanized_zh_morae(buf) or _en_word(buf))
        return morae or [Mora(vowels=["E"])]

    if language == "ja":
        # 日文里夹带拉丁字母（英文词）→ 按文字体系分段
        if re.search(r"[A-Za-z]", text):
            out: list[Mora] = []
            for lang, seg in _split_script_runs(text):
                out.extend(text_to_morae(seg, lang))
            return out or [Mora(coda="nasal")]
        hira = _ja_convert(text)
        morae = _ja_parse_morae(hira)
        return morae or [Mora(coda="nasal")]

    if language == "en":
        # 一个 token 内可能含空格（少见），按词处理后拼接。判定顺序：
        # 1) 合法拼音音节 → 中文罗马音（"shi"/"jiu"）
        # 2) 英文词典收录 → 英文（"hello"/"time"，避免被日文罗马音误吞）
        # 3) 像日文罗马音 → 转假名（"tte"/"kka"/"kyo"/"ka-"）
        # 4) 英文兜底启发式
        for word in re.findall(r"[A-Za-z']+", text) or [text]:
            # 纯 n（n / nn / nnn）在日文罗马音里是拨音 ん，口型闭口；
            # 不能被拼音表当成 "n"+"n" 两个零声母音节（会误出 E）
            if re.fullmatch(r"[nN]+", word):
                morae.append(Mora())
                continue
            # n + 辅音（nna / nte / nka）也是日文拨音开头，交给罗马音解析；
            # n + 元音（na / ni / ne）拼音与日文结果一致，走下面任一分支都行
            if (len(word) >= 2 and word[0] in "nN"
                    and word[1].lower() not in "aiueoy"):
                ja = _ja_romaji_morae(word)
                if ja:
                    morae.extend(ja)
                    continue
            morae.extend(
                _romanized_zh_morae(word)
                or _en_dict_morae(word)
                or _ja_romaji_morae(word)
                or _en_word(word))
        return morae or [Mora(vowels=["E"])]

    raise ValueError(f"不支持的语言代码: {language}（可选 auto/zh/ja/en）")


# ============================================================================
# 外部歌词文件切分
# ============================================================================

def _units_for_run(lang: str, seg: str) -> list[str]:
    """单文字体系的一小段 → 与音符对应的单位列表。"""
    if lang == "zh":
        # 连续汉字逐字
        return list(seg)
    if lang == "ja":
        hira = _to_hiragana(_ja_convert(seg))
        out: list[str] = []
        i = 0
        while i < len(hira):
            ch = hira[i]
            nxt = hira[i + 1] if i + 1 < len(hira) else ""
            if ch in JA_GOJUON or ch == "ふ" or ch in _KATAKANA_SPECIAL:
                if nxt in JA_SMALL:
                    out.append(ch + nxt)
                    i += 2
                else:
                    out.append(ch)
                    i += 1
            elif ch in ("ん", "っ", "ー"):
                out.append(ch)
                i += 1
            else:
                i += 1
        return out
    # en：连字符分隔的音节块各算一个单位
    return [p.strip() for p in seg.split("-") if p.strip()]


_PUNCT = re.compile(
    r"[\s，。、！？；：（）()\[\]【】,.!?;:~…·「」『』"
    + "“”‘’"
    + r"]+"
)


def tokenize_lyrics(text: str, language: str = "auto") -> list[str]:
    """把整段歌词文本切成与音符一一对应的单位。

    推荐写法：一个音符一行 / 一个空格。也支持直接粘贴整段，自动切分：
    - 中文：每个汉字一个单位；
    - 日文：转平假名后每个假名（含拗音、ん）一拍一个单位；
    - 英文：按空格分词，连字符 "-" 分隔的音节块各算一个单位；
    - 一个词 / 一行内中日英混排也能逐段正确切分；
    - 特殊记号 "-"（延音）、"br"（换气）原样保留。
    """
    units: list[str] = []
    text = text.lstrip("﻿")
    raw_tokens = [t for t in re.split(r"[\s]+", text) if t.strip()]

    for token in raw_tokens:
        token = token.strip()
        # 去掉标点（保留内部连字符与撇号）
        token = _PUNCT.sub("", token)
        if not token:
            continue
        if token in ("-", "－") or token.lower() == "br":
            units.append(token)
            continue

        # 按文字体系分段；显式语言时强制汉字 / 假名归属
        runs = _split_script_runs(token)
        if language == "ja":
            runs = [("ja", seg) if lang in ("ja", "zh") else (lang, seg)
                    for lang, seg in runs]
        elif language == "zh":
            runs = [("zh", seg) if lang in ("ja", "zh") else (lang, seg)
                    for lang, seg in runs]
        elif language == "en":
            runs = [("en", token)]

        for lang, seg in runs:
            units.extend(_units_for_run(lang, seg))

    return units
