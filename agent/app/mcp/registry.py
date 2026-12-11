"""MCP 工具声明注册表：扫描 YAML、产出 tools/list、支持热加载。"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml

from app.config import Settings, get_logger, get_settings

logger = get_logger(__name__)

_VALID_EXEC_TYPES = {"internal", "http", "sql", "mcp"}


@dataclass
class ToolSpec:
    """一份 YAML 工具声明。"""

    name: str
    description: str
    input_schema: Dict[str, Any]
    exec_config: Dict[str, Any]
    retry_config: Dict[str, Any] = field(default_factory=dict)
    source_path: str = ""

    def to_tools_list_item(self) -> Dict[str, Any]:
        """MCP tools/list 兼容结构（Function Calling schema）。"""
        return {
            "name": self.name,
            "description": self.description,
            "inputSchema": self.input_schema,
        }

    def to_dict(self) -> Dict[str, Any]:
        """完整声明（供调试接口）。"""
        return {
            **self.to_tools_list_item(),
            "exec": self.exec_config,
            "retry": self.retry_config,
            "sourcePath": self.source_path,
        }


def resolve_tools_dir(settings: Optional[Settings] = None) -> Path:
    """解析工具声明目录；相对路径按 agent/app/ 解析。"""
    cfg = settings or get_settings()
    raw = cfg.mcp_tools_dir.strip()
    path = Path(raw)
    if path.is_absolute():
        return path
    app_root = Path(__file__).resolve().parents[1]
    normalised = raw.replace("\\", "/")
    if normalised.startswith("app/"):
        normalised = normalised[len("app/"):]
    return app_root / normalised


class ToolRegistry:
    """启动时加载、运行期可 reload 的工具声明注册表。"""

    def __init__(self, tools_dir: Optional[str | Path] = None, settings: Optional[Settings] = None) -> None:
        self._settings = settings or get_settings()
        self._dir = Path(tools_dir) if tools_dir is not None else resolve_tools_dir(self._settings)
        self._specs: Dict[str, ToolSpec] = {}

    @property
    def directory(self) -> Path:
        """当前声明目录。"""
        return self._dir

    def load(self) -> List[str]:
        """扫描目录并加载全部 *.yaml；返回工具名列表。"""
        self._dir.mkdir(parents=True, exist_ok=True)
        loaded: List[str] = []
        for path in sorted(self._dir.glob("*.yaml")):
            try:
                with path.open("r", encoding="utf-8") as handle:
                    payload = yaml.safe_load(handle) or {}
                spec = self._parse(payload, path)
            except Exception as exc:
                logger.error(
                    "mcp.registry.invalid",
                    extra={"errorCode": "INVALID_PARAM", "toolName": path.name, "detail": str(exc)},
                )
                continue
            self._specs[spec.name] = spec
            loaded.append(spec.name)
        logger.info(
            "mcp.registry.loaded",
            extra={"toolName": "registry", "detail": "tools=" + ",".join(loaded)},
        )
        return loaded

    def reload(self) -> List[str]:
        """清空后重新加载（热加载：新增 YAML 立即生效，不改编排核心）。"""
        self._specs.clear()
        names = self.load()
        logger.info(
            "mcp.registry.reloaded",
            extra={"toolName": "registry", "chunkIds": names},
        )
        return names

    def _parse(self, payload: Dict[str, Any], path: Path) -> ToolSpec:
        """校验 YAML 必填字段并构造 ToolSpec。"""
        name = str(payload.get("name") or "").strip()
        description = str(payload.get("description") or "")
        input_schema = payload.get("inputSchema") or {}
        exec_config = payload.get("exec") or {}
        retry_config = payload.get("retry") or {}
        if not name:
            raise ValueError("工具声明缺少 name")
        if not isinstance(input_schema, dict) or input_schema.get("type") != "object":
            raise ValueError("inputSchema 必须是 type=object 的 JSON Schema")
        exec_type = str(exec_config.get("type") or "")
        if exec_type not in _VALID_EXEC_TYPES:
            raise ValueError("exec.type 必须是 internal/http/sql/mcp 之一")
        if not str(exec_config.get("target") or exec_config.get("url") or ""):
            raise ValueError("exec 缺少 target/url")
        return ToolSpec(
            name=name,
            description=description,
            input_schema=input_schema,
            exec_config=dict(exec_config),
            retry_config=dict(retry_config),
            source_path=str(path),
        )

    def get(self, name: str) -> Optional[ToolSpec]:
        """按名称取工具声明。"""
        return self._specs.get(name)

    def all(self) -> List[ToolSpec]:
        """返回全部工具声明。"""
        return list(self._specs.values())

    def names(self) -> List[str]:
        """返回全部工具名。"""
        return sorted(self._specs)

    def list_schemas(self) -> List[Dict[str, Any]]:
        """产出 MCP tools/list 兼容列表。"""
        return [spec.to_tools_list_item() for spec in self._specs.values()]

    def as_tools_list(self) -> Dict[str, Any]:
        """产出完整 MCP tools/list 响应体。"""
        return {"tools": self.list_schemas()}
