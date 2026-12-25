from typing import Literal
from pydantic import BaseModel, Field, field_validator


class FeedbackIn(BaseModel):
    relevance: Literal['relevant', 'irrelevant', 'uncertain']
    reason: str = Field(default="", min_length=1, max_length=3000)

    @field_validator('reason')
    @classmethod
    def nonblank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError('Explain your relevance judgment')
        return value.strip()
