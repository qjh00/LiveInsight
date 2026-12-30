"""DEV-49：录屏 OCR 文本版面整理。

把 RapidOCR 逐行输出整理成结构化评论：
  1) 过滤等级徽章数字、界面文案、系统提示（默认过滤）
  2) 同一水平行相邻文本块合并
  3) 依据行间距/左侧对齐/新徽章/冒号/彩色用户名合并多行评论气泡
  4) 用户名与评论正文分离（冒号优先；颜色辅助切分青色/蓝色用户名前缀）
无 bbox 的旧假 OCR 走兼容回退，保持 DEV-48 测试口径。
"""
from __future__ import annotations

import re
import statistics
from dataclasses import dataclass, field

import numpy as np

_BADGE_RE = re.compile(r"^(?:(?:LV|Lv|lv|V|v|等级)\s*)?\d{1,3}$")
_UI_TEXT_EXACT = {
    "直播互动", "说点什么", "属性", "参数", "预计送达",
    "评论", "发送", "更多",
}
_UI_TEXT_REGEX = (
    re.compile(r"^热卖\s*[x×]\s*\d+$", re.IGNORECASE),
    re.compile(r"^说点什么.*$"),
)

# DEV-50：系统提示规则（样本来自真实录屏预览 pv_b318cd54b835.json）
_ENTRY_EXACT = {"来了", "来啦", "来咯", "来辣"}
_LIKE_EXACT = {"赞了", "点赞了", "点了赞", "点了个赞"}
_ENTRY_SUFFIX_RE = re.compile(
    r"^(?P<head>[\s\S]{1,26}?)(?P<tail>来了|来啦|来咯|来辣)(?P<end>[。.!！~～\s]*)$"
)
_LIKE_SUFFIX_RE = re.compile(
    r"^(?P<head>[\s\S]{1,24}?)(?P<tail>点赞了?|点了个?赞|赞了)(?P<end>[。.!！\s]*)$"
)
_SYSTEM_PHRASE_RULES: tuple[tuple[re.Pattern, str], ...] = (
    (re.compile(r"分享了?(?:直播|直播间)"), "share_message"),
    (re.compile(r"通过分享来了"), "share_message"),
    # OCR 错别字容错：加入门直推 / 加入丁直播间 / 加入直播间
    (re.compile(r"加入.{0,4}(?:直播间|直播|直推|门直|丁直)"), "join_message"),
    (re.compile(r"加入了?粉丝团"), "join_message"),
    (re.compile(r"粉丝团灯牌"), "gift_message"),
    (re.compile(r"送出.{0,12}(?:灯牌|礼物|粉丝团|小心心)"), "gift_message"),
    (re.compile(r"粉丝园\s*[x×X]?\s*\d+"), "gift_message"),
    # OCR 错别字容错：关注了王播（主→王）；结尾锚定，避免误伤
    # 「张三：关注了主播在哪里看回放」这类含同子串的真实提问
    (re.compile(r"关注了?[主王]播[。.!！~～\s]*$"), "follow_message"),
    (re.compile(r"为主播(?:点了个?赞|点赞了?)"), "like_message"),
)
# 真实评论尾部粘连的入场小句：「有玻璃海彩脆吗？来了」→ 保留问号前正文
_TRAILING_ENTRY_CLAUSE_RE = re.compile(
    r"^(?P<real>[\s\S]*[？?。!！…])\s*(?:来了|来啦|来咯|来辣)[。.!！~～\s]*$"
)


@dataclass
class LayoutComment:
    author_name: str
    content: str
    confidence: float
    bbox: tuple[int, int, int, int] | None = None
    raw_lines: list[str] = field(default_factory=list)
    # DEV-50：被自动过滤的条目仍保留在预览载荷中供折叠恢复
    filtered: bool = False
    filter_reason: str = ""
    # block_color / colon / color_ratio / color_ratio_rejected /
    # orphan_pair / orphan_content / orphan / empty_colon / placeholder
    author_source: str = ""


@dataclass
class FrameLayoutResult:
    comments: list[LayoutComment]
    raw_blocks: int = 0
    badge_filtered: int = 0
    ui_filtered: int = 0
    merged_line_count: int = 0
    filtered: list[LayoutComment] = field(default_factory=list)

    @property
    def badge_filtered_count(self) -> int:
        return self.badge_filtered

    @property
    def ui_filtered_count(self) -> int:
        return self.ui_filtered


def _strip_trailing_system_clause(text: str) -> str:
    """剥离粘在真实评论尾部的入场小句（需前面已有句读标点，避免误删）。"""
    t = (text or "").strip()
    m = _TRAILING_ENTRY_CLAUSE_RE.match(t)
    if m and len(m.group("real").strip()) >= 2:
        return m.group("real").strip()
    return t


def _classify_system_message(author: str, content: str) -> str | None:
    """返回系统消息原因码；非系统消息返回 None。集中所有确定性句式规则。"""
    a = (author or "").strip()
    c = (content or "").strip()
    core = c.strip(" \t\r\n。.!！~～")
    if core in _ENTRY_EXACT:
        return "entry_message"
    if core in _LIKE_EXACT:
        return "like_message"

    whole = f"{a} {c}".strip() if a else c
    for pattern, reason in _SYSTEM_PHRASE_RULES:
        if pattern.search(whole):
            return reason

    # 没有作者拆分证据时，才对整句做后缀句式判定（保守约束头部形态）
    if not a:
        m = _ENTRY_SUFFIX_RE.match(c)
        if m:
            head = m.group("head").strip()
            if 1 <= len(head) <= 24 and not re.search(r"[？?！!]", head):
                if len(re.findall(r"[。.，,]", head)) <= 2:
                    return "entry_message"
        m = _LIKE_SUFFIX_RE.match(c)
        if m:
            head = m.group("head").strip()
            if 1 <= len(head) <= 24 and not re.search(r"[？?！!]", head):
                return "like_message"
    return None


def _is_system_message(full_text: str) -> bool:
    return _classify_system_message("", full_text) is not None


def classify_color_split_whole(full_text: str) -> str | None:
    """颜色/孤儿路径的整行复查：无冒号整行匹配入场/点赞等后缀句式时给出原因码。

    真实证据（backup/dev-50/replay_result_tight.json）：整行彩色系统入场消息
    「Echo来了」「ohyeah来了」会被颜色比例切分从名字中间切成 Ech+o来了，
    或被整块判为孤儿用户名；带残片作者时 _classify_system_message 的后缀句式
    判定会被跳过。冒号是作者/正文强分隔证据，含冒号文本不在此复查，避免覆盖
    「张三：有玻璃海彩脆吗？来了」这类已由句读剥离处理的真实评论。
    """
    t = (full_text or "").strip()
    if not t or re.search(r"[:：]", t):
        return None
    return _classify_system_message("", t)


# DEV-50 R-50-10：被像素误判为「彩色用户名」的正文长句 / 商品描述保护。
# 真实证据：backup/dev-50/audit_orphans.py 对 replay_result_tight.json 全部
# 30 条 username_only_fragment 的审计，以及 probe_orphan_long2.py 的 bbox/像素
# 取证。「玻璃海还有吗」「套！我拿大平层跟你换嘿嘿嘿」「红灯笼+彩脆+48k格子100g」
# 等完整评价，或因正文块被 _block_style 判为 colored_text，或因与用户名块水平
# 间隙过大被拆行，最终误入默认不勾选的折叠区。命中以下信号时升级为 author=""
# 主列表项（前端统一显示「未识别用户」，默认勾选），遵循「宁保留、勿丢失」口径。
_ORPHAN_PUNCT_RE = re.compile(r"[，。！？!?…]")
_ORPHAN_QUESTION_RE = re.compile(r"(吗|呢|嘛|么|请问|怎么|为什么|为啥|能不能|可不可以|有没有|还有吗)")
_ORPHAN_SOFT_TAIL_RE = re.compile(r"(啊|呀|吧|哇|哦|噢|喔|嘿嘿|哈哈|嘻嘻)[。.!！~～]*$")
_ORPHAN_SPEC_RE = re.compile(
    r"(\d+\s*(?:g|G|kg|KG|ml|mL|克|千克|斤|公斤|盒|包|条|个|件|瓶|袋|罐|支|片))"
    r"|([A-Za-z\u4e00-\u9fff]{1,12}\s*\+\s*[A-Za-z0-9\u4e00-\u9fff+]{1,20})"
)
_ORPHAN_TRADE_HINT_RE = re.compile(
    r"(还有|怎么|如何|为什么|为啥|能不能|可以|请问|看看|想要|返场|返厂|组一个|"
    r"知道|记得|是不是|有没有|下单|新款|来一|来两)"
)
# 用户名常见的字母/数字/间隔/匿名掩码符号；含这些符号的长串不适用「纯中文长句」弱信号
_ORPHAN_NAME_LIKE_RE = re.compile(r"[A-Za-z0-9_*·.\-×]")


def orphan_text_content_signal(text: str) -> str | None:
    """判断彩色孤儿块文本是否更像被误判的正文，而非「仅用户名」残片。

    返回信号码（sentence_punct/question_particle/soft_particle_tail/
    product_spec/trade_hint/long_cjk_sentence）；不像正文时返回 None。

    精度权衡：前五类是强句式/形态信号；``long_cjk_sentence`` 是「宁保留勿丢失」
    的弱信号（>=8 字、中文占比>=0.8、不含用户名常见符号），存在把 8 字以上中文
    昵称误升级为无作者正文的已知限制，误升级条目仍可在预览页取消勾选。
    短昵称（如「甜瓜大王」「玻璃海」）、纯英文 ID、单字/符号碎片、``***`` 匿名
    订单模板保持折叠。
    """
    s = (text or "").strip()
    if not s:
        return None
    # 电商匿名/订单模板（如「致***下单1号商品」）走系统/订单消息语义，不当普通评价
    if "***" in s:
        return None
    if _ORPHAN_PUNCT_RE.search(s):
        return "sentence_punct"
    if _ORPHAN_QUESTION_RE.search(s) and len(s) >= 5:
        return "question_particle"
    if _ORPHAN_SOFT_TAIL_RE.search(s) and len(s) >= 5:
        return "soft_particle_tail"
    if _ORPHAN_SPEC_RE.search(s):
        return "product_spec"
    if _ORPHAN_TRADE_HINT_RE.search(s) and len(s) >= 5:
        return "trade_hint"
    cjk = len(re.findall(r"[\u4e00-\u9fff]", s))
    if len(s) >= 8 and cjk / max(1, len(s)) >= 0.8 and not _ORPHAN_NAME_LIKE_RE.search(s):
        return "long_cjk_sentence"
    return None


@dataclass
class _BlockStyle:
    """DEV-50：块级像素样式角色。"""
    colored_text: bool = False   # 高亮像素以青/蓝高饱和为主（抖音用户名）
    pill_bg: bool = False        # 高饱和彩色药丸底 + 亮色文字（等级/粉丝团牌）


def _block_style(image: np.ndarray | None,
                 bbox: tuple[int, int, int, int] | None) -> _BlockStyle:
    if image is None or bbox is None or not hasattr(image, "shape"):
        return _BlockStyle()
    try:
        import cv2
    except ImportError:
        return _BlockStyle()
    img_h, img_w = image.shape[:2]
    x, y, w, h = bbox
    x0, y0 = max(0, x - 2), max(0, y - 2)
    x1, y1 = min(img_w, x + w + 2), min(img_h, y + h + 2)
    crop = image[y0:y1, x0:x1]
    if crop.size == 0:
        return _BlockStyle()
    try:
        hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    except Exception:
        return _BlockStyle()
    hue, sat, val = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    bright = val >= 140
    if int(bright.sum()) < 4:
        return _BlockStyle()
    blue_text = bright & (sat >= 45) & (hue >= 70) & (hue <= 145)
    blue_ratio = float(blue_text.sum()) / max(1, int(bright.sum()))
    strong_sat_ratio = float((sat >= 70).sum()) / float(sat.size)
    neutral_bright = int((bright & (sat <= 45)).sum())
    # 彩色文字：蓝色笔画占亮像素主导，且块内彩色底面积不占多数（区别于药丸）
    colored_text = blue_ratio >= 0.20 and strong_sat_ratio < 0.60
    # 药丸底：高饱和背景占主导，且存在白色/中性亮文字笔画
    pill_bg = strong_sat_ratio >= 0.45 and neutral_bright >= 4
    return _BlockStyle(colored_text=colored_text, pill_bg=pill_bg)


# DEV-50：OCR 偶尔把「药丸徽章数字 + 用户名/正文」识别成同一个块（如「23Perleta.」）
_GLUED_BADGE_PREFIX_RE = re.compile(r"^[+＋]?(\d{1,3})(?=[A-Za-z\u4e00-\u9fff*])")


def _leading_segment_has_pill(
    image: np.ndarray | None,
    bbox: tuple[int, int, int, int] | None,
    digit_len: int,
) -> bool:
    """仅当前缀数字所在的左侧窄条带具备蓝紫/橙黄药丸底色时返回 True。

    用像素证据门控文本剥离，避免误删真实以数字开头的用户名（如「3WoW」）。
    """
    if image is None or bbox is None or not hasattr(image, "shape"):
        return False
    try:
        import cv2
    except ImportError:
        return False
    x, y, w, h = bbox
    if w <= 0 or h <= 0 or digit_len <= 0:
        return False
    # 数字字宽按块高估算（OCR bbox 常紧贴整段文字，按字符数均分反而不准）
    seg_w = int(min(w * 0.55, max(h * 0.9, digit_len * h * 0.62 + h * 0.28)))
    img_h, img_w = image.shape[:2]
    crop = image[max(0, y - 1):min(img_h, y + h + 1),
                 max(0, x - 1):min(img_w, x + seg_w)]
    if crop.size == 0:
        return False
    try:
        hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    except Exception:
        return False
    hue, sat, val = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    # 抖音等级徽章为蓝紫药丸（OpenCV H 约 95~150），粉丝团牌为橙黄药丸（H 约 5~32）
    blue_pill = (sat >= 70) & (val >= 70) & (hue >= 95) & (hue <= 150)
    orange_pill = (sat >= 80) & (val >= 120) & (hue >= 5) & (hue <= 32)
    bg_ratio = max(float(blue_pill.mean()), float(orange_pill.mean()))
    # 药丸上的白色/浅色数字笔画
    white_digits = int(((val >= 170) & (sat <= 90)).sum())
    return bg_ratio >= 0.35 and white_digits >= 3


@dataclass
class _ColorPrefix:
    has_colored_prefix: bool = False
    prefix_ratio: float | None = None


@dataclass
class _LineBlock:
    text: str
    confidence: float
    bbox: tuple[int, int, int, int] | None
    role: str = "normal"  # normal / username_color / badge_pill
    raw_text: str = ""    # DEV-50：剥离粘连徽章前缀前的 OCR 原文，用于证据留存

    @property
    def cx(self) -> float:
        if not self.bbox:
            return 0.0
        return self.bbox[0] + self.bbox[2] / 2.0

    @property
    def cy(self) -> float:
        if not self.bbox:
            return 0.0
        return self.bbox[1] + self.bbox[3] / 2.0

    @property
    def right(self) -> int:
        return self.bbox[0] + self.bbox[2] if self.bbox else 0

    @property
    def bottom(self) -> int:
        return self.bbox[1] + self.bbox[3] if self.bbox else 0


@dataclass
class _Row:
    blocks: list[_LineBlock]
    text: str = ""
    raw_text: str = ""
    confidence: float = 0.0
    bbox: tuple[int, int, int, int] | None = None
    has_badge: bool = False
    color: _ColorPrefix = field(default_factory=_ColorPrefix)

    @classmethod
    def from_block(cls, block: _LineBlock) -> "_Row":
        row = cls(blocks=[block])
        row.recompute()
        return row

    def add(self, block: _LineBlock) -> None:
        self.blocks.append(block)
        self.recompute()

    def recompute(self) -> None:
        self.blocks.sort(key=lambda b: (b.bbox[0] if b.bbox else 0, b.cy))
        self.text = _join_horizontal_texts([b.text for b in self.blocks])
        self.raw_text = _join_horizontal_texts([b.raw_text or b.text for b in self.blocks])
        total_len = sum(max(1, len(b.text)) for b in self.blocks)
        self.confidence = round(
            sum(b.confidence * max(1, len(b.text)) for b in self.blocks) / max(1, total_len), 4
        )
        self.bbox = _union_bbox([b.bbox for b in self.blocks])

    @property
    def x(self) -> int:
        return self.bbox[0] if self.bbox else 0

    @property
    def right(self) -> int:
        return self.bbox[0] + self.bbox[2] if self.bbox else 0

    @property
    def y(self) -> int:
        return self.bbox[1] if self.bbox else 0

    @property
    def h(self) -> int:
        return self.bbox[3] if self.bbox else 0

    @property
    def bottom(self) -> int:
        return self.bbox[1] + self.bbox[3] if self.bbox else 0

    @property
    def cy(self) -> float:
        return (self.bbox[1] + self.bbox[3] / 2.0) if self.bbox else 0.0

    @property
    def is_orphan_username(self) -> bool:
        """独立成行、无冒号、块级颜色证据表明它是蓝色用户名，且行内没有正文。"""
        if len(self.blocks) != 1:
            return False
        block = self.blocks[0]
        if block.role != "username_color":
            return False
        text = self.text.strip()
        if not text or ":" in text or "：" in text:
            return False
        return not self.color.has_colored_prefix


def _union_bbox(boxes: list[tuple[int, int, int, int] | None]) -> tuple[int, int, int, int] | None:
    valid = [b for b in boxes if b]
    if not valid:
        return None
    x0 = min(b[0] for b in valid)
    y0 = min(b[1] for b in valid)
    x1 = max(b[0] + b[2] for b in valid)
    y1 = max(b[1] + b[3] for b in valid)
    return (x0, y0, max(1, x1 - x0), max(1, y1 - y0))


def _join_horizontal_texts(texts: list[str]) -> str:
    out = ""
    for raw in texts:
        t = (raw or "").strip()
        if not t:
            continue
        if not out:
            out = t
            continue
        if out.endswith((":", "：")) or t.startswith((":", "：")):
            out += t
        elif out[-1] in "，。！？,.!?":
            out += t
        else:
            out += " " + t
    return out


def _join_wrapped_text(left: str, right: str) -> str:
    left = (left or "").rstrip()
    right = (right or "").lstrip()
    if not left:
        return right
    if not right:
        return left
    if left[-1].isascii() and left[-1].isalnum() and right[0].isascii() and right[0].isalnum():
        return left + " " + right
    return left + right


def _is_ui_text(text: str) -> bool:
    t = (text or "").strip().strip("：: ")
    if not t:
        return False
    if t in _UI_TEXT_EXACT:
        return True
    return any(p.search(t) for p in _UI_TEXT_REGEX)


def _body_height(blocks: list[_LineBlock]) -> float:
    rich = [b.bbox[3] for b in blocks if b.bbox and len(b.text) >= 3]
    if not rich:
        rich = [b.bbox[3] for b in blocks if b.bbox]
    return float(statistics.median(rich)) if rich else 24.0


def _is_badge_block(text: str, bbox: tuple[int, int, int, int] | None,
                    body_h: float, img_w: int) -> bool:
    s = (text or "").strip()
    if not bbox or not _BADGE_RE.fullmatch(s):
        return False
    x, _y, w, h = bbox
    if body_h and h > body_h * 0.86:
        return False
    left_zone = img_w > 0 and x <= img_w * 0.35
    narrow = w <= max(4, h * 2.6)
    return left_zone or narrow


def _split_by_colon(text: str) -> tuple[str, str] | None:
    m = re.search(r"[:：]", text or "")
    if not m:
        return None
    author = text[:m.start()].strip()
    content = text[m.end():].strip()
    if not (1 <= len(author) <= 30) or not content:
        return None
    if re.search(r"[，。！？!?]", author):
        return None
    return author, content


def _looks_like_username_prefix(text: str) -> bool:
    m = re.match(r"^\s*([^:：\n]{1,24})[:：]", text or "")
    if not m:
        return False
    author = m.group(1).strip()
    return 1 <= len(author) <= 24 and not re.search(r"[，。！？!?]", author)


def _analyze_color_prefix(image: np.ndarray | None,
                          bbox: tuple[int, int, int, int] | None) -> _ColorPrefix:
    """颜色辅助：找出左侧青色/蓝色用户名文字列与右侧白色正文列的边界比例。"""
    if image is None or bbox is None or not hasattr(image, "shape"):
        return _ColorPrefix()
    try:
        import cv2
    except ImportError:
        return _ColorPrefix()
    img_h, img_w = image.shape[:2]
    x, y, w, h = bbox
    x0, y0 = max(0, x), max(0, y)
    x1, y1 = min(img_w, x + w), min(img_h, y + h)
    if x1 - x0 < 6 or y1 - y0 < 4:
        return _ColorPrefix()
    crop = image[y0:y1, x0:x1]
    try:
        hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    except Exception:
        return _ColorPrefix()
    sat = hsv[..., 1]
    val = hsv[..., 2]
    hue = hsv[..., 0]
    bright = val >= 150
    # 抖音用户名默认青/蓝色（OpenCV hue 70~145）；正文为白/灰低饱和
    colored = bright & (sat >= 35) & (hue >= 70) & (hue <= 145)
    neutral = bright & (sat <= 30)
    th = max(2, int(round(crop.shape[0] * 0.08)))
    col_c = colored.sum(axis=0) >= th
    col_n = neutral.sum(axis=0) >= th
    ncols = len(col_c)
    if ncols < 6 or not bool(col_c.any()):
        return _ColorPrefix()

    gap_allow = max(8, int(ncols * 0.05))
    seen_colored = False
    last_colored = -1
    gap = 0
    prefix_end = None
    for i in range(ncols):
        if col_c[i]:
            seen_colored = True
            last_colored = i
            gap = 0
        elif seen_colored:
            gap += 1
            if gap > gap_allow:
                prefix_end = last_colored
                break
    if prefix_end is None:
        # 用户名一直延伸到末尾：没有正文，不拆
        return _ColorPrefix()

    text_cols = np.where(col_c | col_n)[0]
    if len(text_cols) < 6:
        return _ColorPrefix()
    text_first = int(text_cols[0])
    text_last = int(text_cols[-1])
    if prefix_end <= text_first or text_last <= prefix_end + 2:
        return _ColorPrefix()
    neutral_after = int(col_n[prefix_end + 1:].sum())
    if neutral_after < max(4, int(ncols * 0.04)):
        return _ColorPrefix()
    ratio = (prefix_end - text_first + 1) / max(1, text_last - text_first + 1)
    if not (0.08 <= ratio <= 0.72):
        return _ColorPrefix()
    return _ColorPrefix(has_colored_prefix=True, prefix_ratio=ratio)


def _split_by_color_ratio(
    text: str, ratio: float | None
) -> tuple[str, str, bool] | None:
    """按颜色前缀比例估算作者/正文切分点。

    返回 ``(author, content, hard_cut)``；``hard_cut=True`` 表示窗口内未找到
    空格/冒号分隔符，是按字符数硬切的（文本层没有任何边界互证）。
    """
    if not text or ratio is None:
        return None
    est = int(round(len(text) * ratio))
    best: tuple[float, int] | None = None
    for idx in range(max(1, est - 3), min(len(text) - 1, est + 3) + 1):
        ch = text[idx]
        if ch not in (" ", "\u3000", "\t", ":", "："):
            continue
        score = abs(idx - est) - (1.5 if ch in (":", "：") else 0.0)
        if best is None or score < best[0]:
            best = (score, idx)
    if best is not None:
        i = best[1]
        author = text[:i].strip()
        content = text[i + 1:].strip()
        hard_cut = False
    else:
        # DEV-50：中文用户名与正文之间常无空格/冒号，按颜色边界估算位置直接切
        cut = int(round(len(text) * ratio))
        if not (1 <= cut < len(text)):
            return None
        author = text[:cut].strip()
        content = text[cut:].strip()
        hard_cut = True
    if not (1 <= len(author) <= 24) or not content:
        return None
    if re.search(r"[，。！？!?]", author):
        return None
    return author, content, hard_cut


def _is_ascii_alnum(ch: str) -> bool:
    return bool(ch) and ch.isascii() and ch.isalnum()


def _has_strong_username_evidence(author: str, content: str, hard_cut: bool) -> bool:
    """颜色切分出的作者段是否具备强用户名证据。

    - 切分点是估算窗口内找到的空格/冒号（``hard_cut=False``）：像素颜色边界与
      文本分隔边界互相印证；
    - 硬切时作者段是完整 ASCII 句柄（字母/数字/``_-.·``），且没有把连续 ASCII
      词切断（如 ``Moonlig|ht`` 不算完整句柄）。

    纯中文作者在无分隔符硬切时不具备强证据：中文昵称与中文正文在文本层天然
    歧义，此时应优先避免伪造作者。
    """
    if not hard_cut:
        return True
    a = (author or "").strip()
    c = (content or "").strip()
    if re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.\-·]*", a):
        if _is_ascii_alnum(a[-1]) and _is_ascii_alnum(c[:1]):
            return False
        return True
    # 硬切位置恰好紧邻间隔号/项目符号（真实样本「阿玩玩|·新款薄脆」）：
    # 像素颜色边界与标点边界重合，且作者段自身没有正文特征时视为互证。
    if (
        c[:1] in ("·", "•", "・", "‧")
        and 1 <= len(a) <= 24
        and orphan_text_content_signal(a) is None
    ):
        return True
    return False


def color_ratio_split_guard(
    author: str, content: str, full_text: str, *, hard_cut: bool
) -> str | None:
    """DEV-50 R-50-11：拦截 color_ratio 路径的假作者切分。

    返回拒绝原因码时，调用方应放弃作者切分并保留完整正文（前端统一显示
    「未识别用户」）；可信切分返回 ``None``。只使用确定性的文本形态/切分证据，
    不调用模型、不猜测真实昵称。

    真实样本（backup/dev-50/audit_color_split.py，r5010 回放 33 条 color_ratio）：
    「今天有新阻尼吗」被切成 今/天有新阻尼吗、「发货吗」→发/货吗、
    「Moonlight山茶花还有吗」→Moonlig/ht... 等。
    """
    a = (author or "").strip()
    c = (content or "").strip()
    t = (full_text or "").strip()
    if not a or not c or not t:
        return None

    # 1) 硬切切断连续 ASCII 词：Moonlig|ht... / geige|i可以...
    if hard_cut and _is_ascii_alnum(a[-1]) and _is_ascii_alnum(c[0]):
        return "ascii_token_cut"

    strong = _has_strong_username_evidence(a, c, hard_cut)

    # 2) 作者段自身命中强正文/商品规格信号（如「砖+秘密花园的奶砖和车线本」）。
    #    long_cjk_sentence 是弱信号：作者段命中它时仅在无强证据下拦截，避免把
    #    8 字以上真实中文昵称 + 空格/冒号正文的可信切分误降级。
    sig_author = orphan_text_content_signal(a)
    if sig_author is not None:
        if sig_author != "long_cjk_sentence" or not strong:
            return "author_is_content"

    # 3) 整行命中正文句式/商品规格，且作者段没有强用户名证据
    if not strong and orphan_text_content_signal(t) is not None:
        return "full_text_is_content"

    # 4) 单字作者 + 无分隔符硬切 + 多字正文（今/天有新阻尼吗、发/货吗）。
    #    真实单字昵称存在但在该录屏分布中误切率高；降级后评论内容完整保留、
    #    默认勾选导入，作者统一为「未识别用户」，不丢数据也不伪造昵称。
    if hard_cut and len(a) == 1 and len(c) >= 2:
        return "single_char_author"

    # 5) 极短疑问整句（如「发货吗」「在吗」）：orphan_text_content_signal 对
    #    长度 <5 的疑问词保守不识别，这里在硬切 + 短作者条件下补高精度口径。
    if (
        hard_cut
        and len(a) <= 2
        and re.fullmatch(r"[\u4e00-\u9fff]{1,4}[吗呢嘛么]", t)
    ):
        return "short_question"

    # 6) 极短纯中文硬切残片（r5011 帧级证据：商品卡背景大字、礼物特效浮层、
    #    表情拆碎的评论，如 杨码机/瓶、哈哦/尚、鸟/有）。整句 ≤4 字、作者 1~3
    #    字、正文仅 1 字且无 ASCII 句柄时，颜色前缀更可能来自背景/特效而非真实
    #    用户名；降级为「未识别用户」并保留完整短文本，不丢条目、不伪造作者。
    if (
        hard_cut
        and 1 <= len(a) <= 3
        and len(c) == 1
        and len(t) <= 4
        and re.fullmatch(r"[\u4e00-\u9fff]+", a)
        and re.fullmatch(r"[\u4e00-\u9fff]+", c)
    ):
        return "tiny_hard_cut_fragment"

    return None


def _is_orphan_pair(prev: "_Row", nxt: "_Row", body_h: float) -> bool:
    """孤儿用户名行与紧邻的下一物理行配对（用户名块/正文块分离的录屏形态）。"""
    if not prev.bbox or not nxt.bbox:
        return False
    if nxt.has_badge or nxt.color.has_colored_prefix:
        return False
    if _looks_like_username_prefix(nxt.text):
        return False
    if nxt.blocks and nxt.blocks[0].role == "username_color":
        return False
    gap = nxt.y - prev.bottom
    if gap < -body_h * 0.3 or gap > body_h * 1.1:
        return False
    return True


def _same_row(row: _Row, block: _LineBlock, body_h: float) -> bool:
    if not row.bbox or not block.bbox:
        return False
    x, y, w, h = block.bbox
    ry, rh = row.bbox[1], row.bbox[3]
    overlap = min(y + h, ry + rh) - max(y, ry)
    if overlap < 0.45 * min(h, rh) and abs((y + h / 2) - row.cy) > 0.35 * max(h, rh):
        return False
    gap = x - row.right if x >= row.x else row.x - (x + w)
    if gap > max(6.0, body_h * 1.05):
        return False
    if gap < -body_h * 0.5:
        return False
    return True


def _same_row_colon_led(row: _Row, block: _LineBlock, body_h: float) -> bool:
    """R-50-10：右侧块以冒号开头时，放宽水平间隙与左侧用户名行合并。

    真实证据（probe_orphan_long2.py，t=2.01s）：蓝色用户名「甜瓜大王」
    bbox=(129,313,164,40) 与「：玻璃海大线圈求求」bbox=(354,316,368,35)
    垂直同排、水平间隙 61px，略超 ``_same_row`` 的 body_h*1.05（约 40px）
    阈值而被拆成两行，致用户名进折叠区、正文以「未识别用户」保留。块首冒号
    是作者/正文关系的确定性标点证据，因此在保持垂直同排判定不变的前提下放宽
    水平间隙；但设置宽松上限（240px 或 6 倍行高），避免把选区右侧水印/商品卡
    的远端冒号片段误并到左侧用户名。
    """
    if not row.bbox or not block.bbox:
        return False
    if not (block.text or "").lstrip().startswith((":", "：")):
        return False
    x, y, w, h = block.bbox
    ry, rh = row.bbox[1], row.bbox[3]
    overlap = min(y + h, ry + rh) - max(y, ry)
    if overlap < 0.45 * min(h, rh) and abs((y + h / 2) - row.cy) > 0.35 * max(h, rh):
        return False
    gap = x - row.right if x >= row.x else row.x - (x + w)
    if gap < -body_h * 0.5:
        return False
    if gap > max(body_h * 6.0, 240.0):
        return False
    return True


def _is_continuation(prev: _Row, row: _Row, bubble_left: int, body_h: float) -> bool:
    if not prev.bbox or not row.bbox:
        return False
    if row.has_badge:
        return False
    if _looks_like_username_prefix(row.text):
        return False
    if row.color.has_colored_prefix:
        return False
    gap = row.y - prev.bottom
    if gap < -body_h * 0.5 or gap > body_h * 0.65:
        return False
    if row.x > bubble_left + body_h * 1.0:
        return False
    return True


def _make_layout_comment(
    rows: list["_Row"],
    *,
    author: str,
    content: str,
    author_source: str,
    filtered: bool = False,
    filter_reason: str = "",
) -> LayoutComment:
    total_len = sum(max(1, len(r.text)) for r in rows)
    conf = round(sum(r.confidence * max(1, len(r.text)) for r in rows) / max(1, total_len), 4)
    return LayoutComment(
        author_name=author.strip(),
        content=content.strip(),
        confidence=conf,
        bbox=_union_bbox([r.bbox for r in rows]),
        raw_lines=[r.raw_text or r.text for r in rows],
        filtered=filtered,
        filter_reason=filter_reason,
        author_source=author_source,
    )


def _build_bubble(rows: list[_Row], ui_filtered_ref: list[int]) -> LayoutComment | None:
    if not rows:
        return None
    first = rows[0]
    full_text = first.text
    for r in rows[1:]:
        full_text = _join_wrapped_text(full_text, r.text)

    author = ""
    content = full_text
    author_source = ""

    # 1) 同行多块：首个块已被像素样式判定为蓝色用户名，其余块即正文
    if (
        not author
        and len(first.blocks) >= 2
        and first.blocks[0].role == "username_color"
    ):
        cand_author = first.blocks[0].text.strip().rstrip(":：").strip()
        rest_text = _join_horizontal_texts([b.text for b in first.blocks[1:]])
        if cand_author and rest_text and not re.search(r"[，。！？!?]", cand_author):
            author, content, author_source = cand_author, rest_text, "block_color"

    # 2) 孤儿用户名行 + 后续物理行配对（用户名块与正文块分离）
    if not author and first.is_orphan_username:
        cand_author = first.text.strip().rstrip(":：").strip()
        if cand_author and len(rows) >= 2:
            author = cand_author
            content = rows[1].text
            for r in rows[2:]:
                content = _join_wrapped_text(content, r.text)
            author_source = "orphan_pair"
        elif cand_author:
            # 彩色孤儿块本身可能就是系统消息（如「圆周绿关注了主播」「Echo来了」），
            # 先整行复查后缀句式，再走带作者的短语规则，避免原因码被错标成
            # username_only_fragment
            orphan_reason = (
                classify_color_split_whole(cand_author)
                or _classify_system_message(cand_author, "")
            )
            if orphan_reason:
                ui_filtered_ref[0] += 1
                # 系统消息（如整行彩色「Echo来了」）：整行作为内容展示，
                # 不把整行误标成作者；raw_lines 仍保留 OCR 块证据
                return _make_layout_comment(
                    rows, author="", content=cand_author, author_source="orphan",
                    filtered=True, filter_reason=orphan_reason,
                )
            # R-50-10：彩色孤儿块具备完整正文特征（真实评价被像素误判，或与用户名
            # 拆行后的正文残块）。不折叠、不把整句伪造成作者，按无作者正文进主列表，
            # 前端统一显示「未识别用户」；短昵称/碎片仍走下面的可恢复过滤。
            if orphan_text_content_signal(cand_author):
                return _make_layout_comment(
                    rows, author="", content=cand_author,
                    author_source="orphan_content",
                )
            # 只有用户名、没有正文：作为可恢复过滤项，而不是冒充评论
            ui_filtered_ref[0] += 1
            return _make_layout_comment(
                rows, author=cand_author, content="", author_source="orphan",
                filtered=True, filter_reason="username_only_fragment",
            )

    # 2.5) 「用户名：」后正文为空（OCR 丢正文的残片，真实样本 Caroline.：）
    # 与 _split_by_colon 的作者合法性口径保持一致，含句读的长句不在此拦截
    if not author:
        m_empty_colon = re.match(r"^\s*(?P<name>[\s\S]{1,30}?)[:：]\s*$", full_text)
        if m_empty_colon and not re.search(r"[，。！？!?]", m_empty_colon.group("name")):
            if _is_ui_text(full_text):
                ui_filtered_ref[0] += 1
                return None
            ui_filtered_ref[0] += 1
            return _make_layout_comment(
                rows, author=m_empty_colon.group("name").strip(), content="",
                author_source="empty_colon",
                filtered=True, filter_reason="username_only_fragment",
            )

    # 3) 文本规则：冒号拆分 → 颜色比例拆分（含无分隔符直接切）
    if not author:
        colon_split = _split_by_colon(full_text)
        if colon_split:
            author, content = colon_split
            author_source = "colon"
        elif first.color.has_colored_prefix:
            color_split = _split_by_color_ratio(first.text, first.color.prefix_ratio)
            if color_split:
                cand_author, content_first, hard_cut = color_split
                # OCR 可能把第二个冒号留在作者段开头（真实样本「：Zer0.33：…」）
                cand_author = cand_author.lstrip(":：").strip()
                guard_reason = None
                if cand_author and content_first:
                    guard_reason = color_ratio_split_guard(
                        cand_author, content_first, full_text, hard_cut=hard_cut
                    )
                if guard_reason or not cand_author:
                    # R-50-11：颜色切分缺少可信作者证据（整句正文被硬切成假作者、
                    # ASCII 词被切断、单字作者等）。放弃伪造作者，保留完整正文，
                    # 前端统一显示「未识别用户」；后续系统消息/徽章复查仍照常执行。
                    author = ""
                    content = full_text
                    author_source = "color_ratio_rejected"
                else:
                    author, content = cand_author, content_first
                    author_source = "color_ratio"
                    for r in rows[1:]:
                        content = _join_wrapped_text(content, r.text)

    # 4) 统一清理 OCR 残留的正文前导冒号（无作者整行「：…」，或 block_color /
    # orphan_pair 合并进来的带冒号正文块，如真实帧「甜瓜大王」+「：玻璃海…」），
    # 再剥离粘连在真实评论尾部的入场小句
    content = re.sub(r"^[\s：:]+", "", content)
    content = _strip_trailing_system_clause(content)

    if _is_ui_text(content) or _is_ui_text(full_text):
        ui_filtered_ref[0] += 1
        return None

    # 5) 系统消息：不丢弃，返回 filtered 条目供页面折叠区恢复
    # color_ratio 路径下整行可能是被错误切开的系统入场消息（如 Echo来了），
    # 先用整行原文复查后缀句式；含冒号强证据或其他路径仍按作者+正文分类
    whole_reason = (
        classify_color_split_whole(full_text)
        if author_source in ("color_ratio", "color_ratio_rejected")
        else None
    )
    reason = whole_reason or _classify_system_message(author, content)
    if reason:
        ui_filtered_ref[0] += 1
        if whole_reason:
            # 整行是被误切的系统消息：折叠区按整行原文展示，不保留假作者切分
            return _make_layout_comment(
                rows, author="", content=full_text.strip(), author_source=author_source,
                filtered=True, filter_reason=reason,
            )
        return _make_layout_comment(
            rows, author=author, content=content, author_source=author_source,
            filtered=True, filter_reason=reason,
        )

    if not content.strip():
        return None

    # 6) 纯数字兜底：几何/药丸判定漏网的疑似徽章，进入可恢复过滤区
    if not author and _BADGE_RE.fullmatch(content.strip()):
        ui_filtered_ref[0] += 1
        return _make_layout_comment(
            rows, author="", content=content.strip(), author_source=author_source,
            filtered=True, filter_reason="suspect_badge_number",
        )

    return _make_layout_comment(
        rows, author=author, content=content, author_source=author_source
    )


def assemble_frame_comment_layout(
    image: np.ndarray | None,
    blocks,
    *,
    min_confidence: float = 0.5,
) -> FrameLayoutResult:
    """把一帧 OCR 文本块整理成评论列表与统计（纯函数，不访问数据库）。"""
    valid: list[_LineBlock] = []
    for b in blocks or []:
        text = (getattr(b, "text", "") or "").strip()
        if not text:
            continue
        conf = float(getattr(b, "confidence", 0.0) or 0.0)
        if conf < min_confidence:
            continue
        bbox = getattr(b, "bbox", None)
        if bbox is not None:
            bbox = tuple(int(v) for v in bbox)
            if len(bbox) != 4:
                bbox = None
        valid.append(_LineBlock(text=text, confidence=conf, bbox=bbox))

    raw_blocks = len(valid)
    if not valid:
        return FrameLayoutResult(comments=[], raw_blocks=0)

    has_any_bbox = any(b.bbox is not None for b in valid)
    if not has_any_bbox:
        # 旧假 OCR 兼容回退：每块一条，不做几何整理，仍支持冒号拆分与系统/兜底过滤
        ui_count = 0
        comments: list[LayoutComment] = []
        filtered_items: list[LayoutComment] = []
        for b in valid:
            if _is_ui_text(b.text):
                ui_count += 1
                continue
            m_empty_colon = re.match(r"^\s*(?P<name>[\s\S]{1,30}?)[:：]\s*$", b.text)
            if m_empty_colon and not re.search(r"[，。！？!?]", m_empty_colon.group("name")):
                ui_count += 1
                filtered_items.append(LayoutComment(
                    author_name=m_empty_colon.group("name").strip(), content="",
                    confidence=round(b.confidence, 4), bbox=None, raw_lines=[b.text],
                    filtered=True, filter_reason="username_only_fragment",
                    author_source="empty_colon",
                ))
                continue
            split = _split_by_colon(b.text)
            if split:
                author, content, source = split[0], split[1], "colon"
            else:
                # 无作者可拆时清理 OCR 残留前导冒号
                author, content, source = "", re.sub(r"^[\s：:]+", "", b.text), ""
            content = _strip_trailing_system_clause(content)
            reason = _classify_system_message(author, content)
            if reason:
                ui_count += 1
                filtered_items.append(LayoutComment(
                    author_name=author, content=content.strip(),
                    confidence=round(b.confidence, 4), bbox=None, raw_lines=[b.text],
                    filtered=True, filter_reason=reason, author_source=source,
                ))
                continue
            if not author and _BADGE_RE.fullmatch(content.strip()):
                ui_count += 1
                filtered_items.append(LayoutComment(
                    author_name="", content=content.strip(),
                    confidence=round(b.confidence, 4), bbox=None, raw_lines=[b.text],
                    filtered=True, filter_reason="suspect_badge_number",
                ))
                continue
            comments.append(LayoutComment(
                author_name=author, content=content, confidence=round(b.confidence, 4),
                bbox=None, raw_lines=[b.text], author_source=source,
            ))
        return FrameLayoutResult(
            comments=comments, raw_blocks=raw_blocks, ui_filtered=ui_count,
            filtered=filtered_items,
        )

    img_w = int(image.shape[1]) if image is not None and hasattr(image, "shape") else 0
    body_h = _body_height(valid)

    # 1a) 块级像素样式（DEV-50：彩色用户名 / 高饱和徽章药丸）
    styles: dict[int, _BlockStyle] = {}
    for b in valid:
        styles[id(b)] = _block_style(image, b.bbox)
        if styles[id(b)].colored_text:
            b.role = "username_color"

    # 1b) 徽章判定：几何规则 OR 纯数字 + 药丸底
    badge_filtered = 0
    ui_filtered_ref = [0]
    badge_centers: list[tuple[float, int]] = []  # (center_y, height)
    badge_blocks: list[_LineBlock] = []
    badge_ids: set[int] = set()
    for b in valid:
        geometric = _is_badge_block(b.text, b.bbox, body_h, img_w)
        pill_number = bool(_BADGE_RE.fullmatch(b.text.strip())) and styles[id(b)].pill_bg
        if geometric or pill_number:
            badge_ids.add(id(b))
            badge_blocks.append(b)
            badge_filtered += 1
            if b.bbox:
                badge_centers.append((b.cy, b.bbox[3]))

    # 1c) 粉丝团名称块：药丸底短文本且与已判定徽章同排紧邻（如「粉海」+「13」）
    for b in valid:
        if id(b) in badge_ids or not b.bbox:
            continue
        s = b.text.strip()
        style = styles[id(b)]
        if not style.pill_bg or not (1 <= len(s) <= 10):
            continue
        if re.search(r"[:：，。！？!?]", s):
            continue
        for tb in badge_blocks:
            if not tb.bbox:
                continue
            if abs(b.cy - tb.cy) > max(body_h * 0.6, (b.bbox[3] + tb.bbox[3]) * 0.3):
                continue
            gap = min(
                abs(b.bbox[0] - (tb.bbox[0] + tb.bbox[2])),
                abs(tb.bbox[0] - (b.bbox[0] + b.bbox[2])),
            )
            if gap <= body_h * 1.5:
                badge_ids.add(id(b))
                badge_blocks.append(b)
                badge_filtered += 1
                if b.bbox:
                    badge_centers.append((b.cy, b.bbox[3]))
                break

    # 1d) 徽章/界面文案预过滤
    remaining: list[_LineBlock] = []
    for b in valid:
        if id(b) in badge_ids:
            continue
        if _is_ui_text(b.text):
            ui_filtered_ref[0] += 1
            continue
        remaining.append(b)

    # 1e) 粘连徽章前缀剥离：OCR 把「23Perleta.」「7全阻尼」识别成同一块时，
    # 仅在左侧条带检测到药丸底色（像素证据）才去掉前缀数字，原文保留在 raw_text。
    for b in remaining:
        if not b.bbox:
            continue
        m = _GLUED_BADGE_PREFIX_RE.match(b.text)
        if not m:
            continue
        if _leading_segment_has_pill(image, b.bbox, len(m.group(1))):
            b.raw_text = b.text
            b.text = b.text[m.end():].strip()

    if not remaining:
        return FrameLayoutResult(
            comments=[], raw_blocks=raw_blocks, badge_filtered=badge_filtered,
            ui_filtered=ui_filtered_ref[0],
        )

    # 2) 同一水平行合并
    rows: list[_Row] = []
    for b in sorted(remaining, key=lambda x: (x.cy, x.cx)):
        if not b.bbox:
            rows.append(_Row.from_block(b))
            continue
        placed = False
        for row in reversed(rows[-4:]):
            # R-50-10：常规同行判定失败后，前导冒号正文块可用更宽间隙与左侧
            # 用户名行配对（冒号是确定性的作者/正文分隔证据）
            if _same_row(row, b, body_h) or _same_row_colon_led(row, b, body_h):
                row.add(b)
                placed = True
                break
        if not placed:
            rows.append(_Row.from_block(b))
    rows.sort(key=lambda r: (r.y, r.x))

    # 3) 徽章归属行 & 颜色前缀分析
    for row in rows:
        if row.bbox and badge_centers:
            row.has_badge = any(
                abs(row.cy - bcy) <= max(body_h * 0.55, bh * 0.6)
                for bcy, bh in badge_centers
            )
        row.color = _analyze_color_prefix(image, row.bbox)

    # 4) 多行评论气泡合并（含 DEV-50 孤儿用户名行配对）
    comments: list[LayoutComment] = []
    filtered_items: list[LayoutComment] = []
    current: list[_Row] = []
    merged_lines = 0

    def _flush() -> None:
        nonlocal current
        if current:
            comment = _build_bubble(current, ui_filtered_ref)
            if comment is not None:
                if comment.filtered:
                    filtered_items.append(comment)
                else:
                    comments.append(comment)
            current = []

    for row in rows:
        if not current:
            current = [row]
            continue
        prev = current[-1]
        bubble_left = min(r.x for r in current)
        orphan_pair = (
            len(current) == 1
            and current[0].is_orphan_username
            and _is_orphan_pair(current[0], row, body_h)
        )
        if orphan_pair:
            current.append(row)
            merged_lines += 1
        elif _is_continuation(prev, row, bubble_left, body_h):
            current.append(row)
            merged_lines += 1
        else:
            _flush()
            current = [row]
    _flush()

    return FrameLayoutResult(
        comments=comments,
        raw_blocks=raw_blocks,
        badge_filtered=badge_filtered,
        ui_filtered=ui_filtered_ref[0],
        merged_line_count=merged_lines,
        filtered=filtered_items,
    )
