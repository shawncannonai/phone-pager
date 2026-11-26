"""phone-pager: long text paged to a phone, with no model call."""
from .core import CALLBACK, DEFAULT_MAX_CHARS, NEXT_RE, Pager, file_page, is_next, page_text, split_text, text_page

__all__ = ["Pager", "NEXT_RE", "CALLBACK", "DEFAULT_MAX_CHARS", "is_next", "split_text", "file_page", "text_page",
           "page_text"]
__version__ = "0.1.0"
