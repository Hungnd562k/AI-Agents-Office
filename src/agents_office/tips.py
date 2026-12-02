"""Loading tips: mẹo ngắn hiện lúc chờ (dò công cụ, mở tòa nhà).

Tips lưu ở `tips.txt` cạnh module: UTF-8, mỗi dòng một tip, bỏ dòng trống và dòng `#`.
"""

from __future__ import annotations

import random
from pathlib import Path

TIPS_FILE = Path(__file__).with_name("tips.txt")


def load_tips(path: Path | str | None = None) -> list[str]:
    """Đọc tips từ file; file thiếu hoặc đọc lỗi thì trả [] (tip không đáng làm hỏng UI)."""
    try:
        text = Path(path or TIPS_FILE).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return []
    return [s for line in text.splitlines()
            if (s := line.strip()) and not s.startswith("#")]


def random_tip(tips: list[str] | None = None, rng: random.Random | None = None) -> str | None:
    """Một tip ngẫu nhiên; None nếu không có tip nào."""
    if tips is None:
        tips = load_tips()
    if not tips:
        return None
    return (rng or random).choice(tips)
