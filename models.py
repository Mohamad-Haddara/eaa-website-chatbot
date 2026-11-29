"""
First - Define Pydantic model

Data shapes shared by the API

- Create Pydantic models to validate user input data
- Handle validation errors with proper error handling
- Use optional fields and field constraints in our model
- Work with JSON data validation methods


Pydantic vs dataclass
    - ChatRequest comes from the browser - so it requires a validation
    - Passage, SourceDoc, and TokenUsage - are built by our own code

Data Models:

- ChatRequest - ChatTurn: What the widget sends to POST /api/chat (validated by Pydantic)

"""

from pydantic import BaseModel, Field, ValidationError
from typing import Literal
import json 
from dataclasses import dataclass, field


Lang = Literal['en', 'ar']
SourceType = Literal["web", "pdf"]



# It is a shape of one earlier message - that the widget sends back with each new question.
# 1. The widget keeps the history in the browser tab session storage. It stays when the visitor moves to another page and is gone when they close the tab.
# 2. Each request carries it. The widget sends the new question plus the earlier messages, and each item in history is one ChatTurn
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

    question: 'xyz?'
    history: [
            {'role': 'user', 'content': 'What is Educate A Child?'},
            {'role': 'assistant', 'content': 'Educate A Chils is a programme of EAA that ... '}
    ]

    3. The server use it for that one request, then forgets it:
        * clean_history() -> return list[ChatTurn]: the last 6 turns, each cut to 1,500 chars, with old [1] citation markers removed.
        * build_rewrite_messages() -> uses the history to turn a follow-up
        * build_answer_messages()  -> puts the earlier turns before the new question, so the model knows what 'its' means
    """
    question: str = Field(min_length=1, max_length=2000) # Adding some constraints. The real limit is the MAX_QUESTION_CHARS
    history: list[ChatTurn] = Field(default_factory=list, max_length=20) # list of ChatTurn up to 20
    lang: Lang | None   # the page language; used only when the question has no letters - en, ar or None



# Turn one AI search result (a dict) into a Passage. Frozen = True ~ because it never changes after that.
@dataclass(frozen=True)
class Passage:
    """One chunk returned by Azure AI Search."""
    chunk_id: str # index key, for example "a1b2c3_pages_4"
    parent_id: str # key of the whole web page or PDF the chunk came from
    title: str  # page title, or the PDF file name
    text: str   # the chunk text (about 2,000 characters)
    source_type: SourceType # "web" when a chunk has a page URL, otherwise "pdf"
    url: str | None    #  web page URL, None for PDFs
    blob_url: str | None # PDF blob URL, None for web pages
    score: float | None     # semantic ranker score from 0 to 4; None if the ranker was unavailable 



@dataclass
class SourceDoc:
    """One web page or PDF that the answer may cite as [n]"""

    n: int # citation number, starting at 1
    title: str
    source_type: SourceType
    url: str | None # Link shown to the visitor; None when therte is notthing to link to
    passages: list[Passage] = field(default_factory=list)

    def to_event(self) -> dict[str, object]:
        """
        Return public part of this source for the 'sources' stream event.

        Example output: {"n":1, "title": "About us", "type": "web", "url":"https://..."}
        The passage text is not included because the widget never needs it.
        """

        return {"n": self.n, "title": self.title, "type": self.source_type, "url": self.url}



# Hold the tokjen count for one answer. stream() fills it in when the stream ends, which why it is not frozen, and the counts go into the chat_completed log for cost tracking
@dataclass
class TokenUsage:
    """
    Token counts for one answer. The chat model fills this when the stream ends.
    """
    prompt_tokens: int = 0
    completion_tokens: int = 0  # includes reasoning tokens on reasoning model
    reasoning_tokens: int = 0
    finish_reason: str | None = None # "stop", "length" or "content_filter"


