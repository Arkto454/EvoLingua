"""用户确认术语的规范化、匹配和指纹；不访问数据库或模型。"""

import hashlib
import json
import re
from dataclasses import dataclass


TARGET_LANGUAGES = ("简体中文", "繁體中文", "English", "日本語")
MAX_SOURCE_LENGTH = 200
MAX_TRANSLATION_LENGTH = 500


@dataclass(frozen=True)
class PreferenceSnapshot:
    text: str
    target: str
    terms: list[dict]


def _check_target(target: str) -> None:
    if target not in TARGET_LANGUAGES:
        raise ValueError("请选择支持的目标语言。")


def _clean_field(value: str, label: str, limit: int) -> str:
    if not isinstance(value, str) or "\x00" in value:
        raise ValueError(f"{label}格式无效。")
    value = value.strip()
    if not value or len(value) > limit:
        raise ValueError(f"{label}须为 1–{limit} 字符。")
    return value


def normalize_preference(source: str, target: str, translation: str) -> dict:
    """保留显示用大小写，另生成统一空白、忽略大小写的匹配键。"""
    _check_target(target)
    source = " ".join(_clean_field(source, "原词", MAX_SOURCE_LENGTH).split())
    translation = _clean_field(translation, "指定译法", MAX_TRANSLATION_LENGTH)
    return {
        "source": source,
        "source_key": source.casefold(),
        "target": target,
        "translation": translation,
    }


def resolve_preferences(text: str, target: str, preferences) -> list[dict]:
    """仅匹配当前原文；从左到右，同一起点优先长词组，返回排序后的术语对。"""
    _check_target(target)
    terms = {
        item["source_key"]: item["translation"]
        for item in preferences
        if item["target"] == target and item["scope"] == "global"
    }
    if not terms:
        return []

    alternatives = sorted(terms, key=lambda source: (-len(source), source))
    pattern = re.compile(r"(?<!\w)(?:" + "|".join(map(re.escape, alternatives)) + r")(?!\w)")
    matching_text = " ".join(text.split()).casefold()
    matched = {match.group(0) for match in pattern.finditer(matching_text)}
    return [{"source": source, "translation": terms[source]} for source in sorted(matched)]


def make_preferences_fingerprint(
    effective_preferences: list[dict], *, sense_hints: list[dict] | None = None,
) -> str:
    """直接序列化已解析的同一份生效列表，不重新查库、匹配或加入管理信息。"""
    effective = {"terms": effective_preferences, "sense_hints": sense_hints} if sense_hints else effective_preferences
    serialized = json.dumps(effective, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()
