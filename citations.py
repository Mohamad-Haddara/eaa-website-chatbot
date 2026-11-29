


import re

# Matches the citation marker such as [1] or [12]. Only for one or two digits.
CITATION_RE = re.compile(r"\[(\d{1,2})\]") 



def strip_citations(text: str) -> str:
    """
    Return the text without [n] markers, for earlier answers sent back as chat history.

    Example: 'EAA works in 60 countries [1]' -> 'EAA works in 60 countries'
    """

    without = CITATION_RE.sub("", text)

    return re.sub(r"[ \t]+([.,;:!?،])", r"\1", without).strip()