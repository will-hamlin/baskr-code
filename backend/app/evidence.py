"""Human-attributed links between research context and observed papers."""
from typing import Literal
from pydantic import BaseModel, Field


class EvidenceIn(BaseModel):
    relation: Literal['supports', 'contradicts', 'uncertain']
    explanation: str = Field(min_length=1, max_length=3000)
    excerpt: str | None = Field(default=None, max_length=5000)
