import random

from agents_office.tips import TIPS_FILE, load_tips, random_tip


def test_load_tips_skips_blank_and_comment_lines(tmp_path):
    f = tmp_path / "tips.txt"
    f.write_text("# chú thích\n\n  Mẹo một  \n   \n  # thụt lề vẫn là chú thích\nMẹo hai\n",
                 encoding="utf-8")
    assert load_tips(f) == ["Mẹo một", "Mẹo hai"]


def test_load_tips_missing_file_returns_empty(tmp_path):
    assert load_tips(tmp_path / "khong-co.txt") == []


def test_load_tips_bad_encoding_returns_empty(tmp_path):
    f = tmp_path / "tips.txt"
    f.write_bytes(b"\xff\xfe\xfa")
    assert load_tips(f) == []


def test_default_tips_file_not_empty():
    assert TIPS_FILE.is_file()
    tips = load_tips()
    assert len(tips) >= 12
    assert all(t and not t.startswith("#") for t in tips)


def test_random_tip_empty_list_is_none():
    assert random_tip([]) is None


def test_random_tip_deterministic_with_rng():
    tips = ["a", "b", "c", "d"]
    expected = random.Random(0).choice(tips)
    assert random_tip(tips, rng=random.Random(0)) == expected
    assert random_tip(tips, rng=random.Random(0)) in tips


def test_random_tip_defaults_to_tips_file():
    assert random_tip() in load_tips()
