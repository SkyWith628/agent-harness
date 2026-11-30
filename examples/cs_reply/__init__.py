"""직구곰 CS 응대 사례 (단순화·가상 데이터). SPEC은 examples.cs_reply.spec, 평가 어댑터는 .eval."""

from examples.cs_reply.domain import (
    HANDOFF_TEXT,
    CsCtx,
    CsInput,
    InMemoryOrderStore,
    InMemoryOutbox,
    Reply,
    classify,
)
from examples.cs_reply.model import CsModel, SimulatedCsModel
from examples.cs_reply.spec import SPEC, SPEC_MEMORY, CsDeps

__all__ = [
    "HANDOFF_TEXT",
    "SPEC",
    "SPEC_MEMORY",
    "CsCtx",
    "CsDeps",
    "CsInput",
    "CsModel",
    "InMemoryOrderStore",
    "InMemoryOutbox",
    "Reply",
    "SimulatedCsModel",
    "classify",
]
