"""
First - Define Pydantic model

Data shapes shared by the API

- Create Pydantic models to validate user input data
- Handle validation errors with proper error handling
- Use optional fields and field constraints in our model
- Work with JSON data validation methods

Data Models:

- ChatRequest - ChatTurn: What the widget sends to POST /api/chat (validated by Pydantic)

"""

from pydantic import BaseModel, Field, ValidationError
from typing import Literal
import json 
from dataclasses import dataclass, field


Lang = Literal['en', 'ar']
SourceType = Literal["web", "pdf"]

class ChatTurn(BaseModel):
    """
    One earlier message of the conversation, sent back by the widget.
    """
    role: Literal["user", "assistant"]
    content: str = Field(max_length=4000)


# Validating User Input
class ChatRequest(BaseModel):
    """
    Body of POST /api/chat

    Example: {"question": "What does EAA do?", "history": []}
    """
    question: str = Field(min_length=1, max_length=2000) # Adding some constraints. The real limit is the MAX_QUESTION_CHARS
    history: list[ChatTurn] = Field(default_factory=list, max_length=20)




@dataclass(frozen=True)
class Passage:
    """One chunk returned by Azure AI Search."""
    chunk_id: str # index key, for example "a1b2c3_pages_4"
    parent_id: str # key of the whole web page or PDF the chunk came from
    title: str  # page title, or the PDF file name
    Source_type: SourceType # "web" when a chunk has a page URL, otherwise "PDF"
    url: str | None    #  web page URL, None for PDFs
    blob_url: str | None # PDF blob URL, None for web pages
    score: float | None     # semantic ranker score from 0 to 4; None if the ranker was unavailable 



@dataclass
class SourceDoc:
    """One web page or PDF that the answer may cite as [n]"""

    n: int # citation number, starting at 1
    title: str
    source_type: SourceType
    url: str | None # Link shown to the visitor; Nohne when therte is notthing to link to
    passages: list[Passage] = field(default_factory=list)

    def to_event(self) -> dict[str, object]:
        """
        Return public part of this source for the 'sources' stream event.

        Example output: {"n":1, "title": "About us", "type": "web", "url":"https://..."}
        The passage text is not included because the widget never needs it.
        """

        return {"n": self.n, "title": self.title, "type": self.source_type, "url": self.url}


@dataclass
class TokenUsage:
    """
    Token counts for one answer. The chat model fills this when the stream ends.
    """
    prompt_tokens: int = 0
    completion_tokens: int = 0  # includes reasoning tokens on reasoning model
    reasoning_tokens: int = 0
    finish_reason: str | None = None # "stop", "length" or "content filter"


