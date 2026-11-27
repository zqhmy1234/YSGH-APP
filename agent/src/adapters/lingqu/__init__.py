"""Lingqu (灵渠): the model-provider gateway between the agent and LLM APIs."""

from __future__ import annotations

from .catalog import Catalog, CatalogError, load_catalog
from .contracts import LLMRequest, LLMResponse, ModelProfile, ModelReply, ModelRequest, ProviderId, ToolCall
from .errors import PortError, PortTimeout, PortUnavailable
from .gateway import LingquGateway
from .router import RoutingPolicy

__all__ = [
    "Catalog",
    "CatalogError",
    "LLMRequest",
    "LLMResponse",
    "LingquGateway",
    "ModelProfile",
    "ModelReply",
    "ModelRequest",
    "PortError",
    "PortTimeout",
    "PortUnavailable",
    "ProviderId",
    "RoutingPolicy",
    "ToolCall",
    "load_catalog",
]
