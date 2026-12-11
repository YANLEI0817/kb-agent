"""可选 OCR 适配器：三重探测 + 逐页识别 + 失败标记（DESIGN_INCREMENT §2.1 #3）。

三重探测（决策 B / PRD Q1）：
    1. ``pytesseract`` 可导入；
    2. 系统存在 ``tesseract`` 可执行文件；
    3. ``OCR_ENABLED`` 判定（``auto`` → 前两项满足即启用；``true`` → 强制尝试；
       ``false`` → 关闭）。

任一条件不满足 ⇒ ``enabled()=False``，调用方把无文字层页计入
``parserInfo.skippedPages``，**绝不阻断**入库（PRD E1/E2）。

本模块与 ``pdf_engines.py`` 是唯一允许 ``import pytesseract`` 的位置。
"""
from __future__ import annotations

import shutil
from dataclasses import dataclass, field
from typing import Any, Dict, Optional

from app.config import Settings, get_logger, get_settings

logger = get_logger(__name__)

#: ``shutil.which`` 探测的 tesseract 可执行文件名
TESSERACT_BINARY = "tesseract"


def _module_available(module_name: str) -> bool:
    """探测模块是否可导入（``sys.modules[name] = None`` 亦判定为不可用）。"""
    try:
        __import__(module_name)
        return True
    except Exception:  # ImportError / 安装残缺
        return False


def _binary_available(binary: str = TESSERACT_BINARY) -> bool:
    """探测系统 PATH 中是否存在可执行文件。"""
    try:
        return shutil.which(binary) is not None
    except Exception:  # pragma: no cover - 极端环境
        return False


@dataclass
class OcrStatus:
    """OCR 能力快照，供日志与 ``/internal/health.details.parser.ocr`` 使用。"""

    module: bool = False
    binary: bool = False
    requested: str = "auto"
    enabled: bool = False
    reason: str = "unavailable"
    lang: str = "chi_sim+eng"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "module": self.module,
            "binary": self.binary,
            "requested": self.requested,
            "enabled": self.enabled,
            "reason": self.reason,
            "lang": self.lang,
        }

    @property
    def label(self) -> str:
        """``auto:unavailable`` / ``true:ready`` 形态的简短标签。"""
        return f"{self.requested}:{'ready' if self.enabled else self.reason}"


@dataclass
class OcrResult:
    """单页 OCR 结果：``text`` 为 None 表示该页识别失败（计入 skippedPages）。"""

    text: Optional[str] = None
    lang: str = ""
    reason: str = ""

    @property
    def ok(self) -> bool:
        return bool(self.text)


class OcrAdapter:
    """OCR 适配器：探测式启用、逐页识别、失败不抛出。"""

    def __init__(self, settings: Optional[Settings] = None) -> None:
        self._settings = settings or get_settings()
        self._status: OcrStatus = self.probe(self._settings)

    # ------------------------------------------------------------------ 探测
    @staticmethod
    def probe(settings: Optional[Settings] = None) -> OcrStatus:
        """三重探测并返回 ``OcrStatus``（不抛异常）。

        Args:
            settings: 配置；缺省用全局单例。

        Returns:
            ``OcrStatus``，其中 ``enabled`` 表示 OCR 是否**实际可用**。
        """
        cfg = settings or get_settings()
        requested = (cfg.ocr_enabled or "auto").strip().lower()
        lang = cfg.ocr_lang or "chi_sim+eng"
        module_ok = _module_available("pytesseract")
        binary_ok = _binary_available()
        if requested == "false":
            return OcrStatus(module_ok, binary_ok, requested, False, "disabled", lang)
        if not module_ok:
            return OcrStatus(module_ok, binary_ok, requested, False, "unavailable", lang)
        if not binary_ok:
            # pytesseract 装了但系统无 tesseract 二进制：仍视为不可用（ENV6 实测场景）
            return OcrStatus(module_ok, binary_ok, requested, False, "unavailable", lang)
        return OcrStatus(module_ok, binary_ok, requested, True, "ready", lang)

    # ------------------------------------------------------------------ 状态
    def enabled(self) -> bool:
        """OCR 是否实际可用。"""
        return bool(self._status.enabled)

    def status(self) -> Dict[str, Any]:
        """返回能力快照字典（含 ``label``，如 ``auto:unavailable``）。"""
        payload = self._status.to_dict()
        payload["label"] = self._status.label
        return payload

    @property
    def lang(self) -> str:
        """当前 OCR 语言串。"""
        return self._status.lang

    def refresh(self, settings: Optional[Settings] = None) -> OcrStatus:
        """重新探测（配置热切换/测试注入时使用）。"""
        if settings is not None:
            self._settings = settings
        self._status = self.probe(self._settings)
        return self._status

    # ------------------------------------------------------------------ 识别
    def recognize(self, image_bytes: Optional[bytes], lang: Optional[str] = None) -> OcrResult:
        """识别单页图像；任何失败都返回 ``OcrResult(text=None)``，**不抛异常**。

        Args:
            image_bytes: PNG/JPEG 等图像字节；None/空 直接判失败。
            lang: tesseract 语言串；缺省用 ``OCR_LANG``。

        Returns:
            ``OcrResult``；``ok=False`` 时调用方计入 ``skippedPages``。
        """
        language = (lang or self._status.lang or "chi_sim+eng").strip()
        if not self._status.enabled:
            return OcrResult(text=None, lang=language, reason=self._status.reason)
        if not image_bytes:
            return OcrResult(text=None, lang=language, reason="empty_image")
        try:
            import io  # noqa: PLC0415 - 标准库

            import pytesseract  # noqa: PLC0415 - 可选库惰性导入
            from PIL import Image  # noqa: PLC0415 - pytesseract 的间接依赖

            with Image.open(io.BytesIO(image_bytes)) as image:
                text = pytesseract.image_to_string(image, lang=language) or ""
        except Exception as exc:  # 语言包缺失 / tesseract 报错 / 图像损坏
            logger.warning(
                "ocr.recognize.failed",
                extra={
                    "fallback_reason": type(exc).__name__,
                    "toolName": "ocr",
                    "detail": f"lang={language}",
                },
            )
            return OcrResult(text=None, lang=language, reason=f"ocr_failed:{type(exc).__name__}")
        cleaned = text.strip()
        if not cleaned:
            return OcrResult(text=None, lang=language, reason="empty_text")
        return OcrResult(text=cleaned, lang=language, reason="")


@dataclass
class OcrProbeResult:
    """（保留结构）批量探测结果占位，便于未来扩展多语言探测。"""

    statuses: Dict[str, OcrStatus] = field(default_factory=dict)
