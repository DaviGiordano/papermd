"""papermd: extract clean, structured content from research articles."""
from ._version import __version__
from .arxiv import ExtractionError
from .core import ExtractOptions, extract
from .fetch import FetchError, Fetcher
from .images import save_images
from .model import Block, Document, Footnote, Reference, Section
from .render import RenderOptions, to_dict, to_json, to_markdown, to_text
from .sources import SourceError

__all__ = [
    "__version__", "extract", "ExtractOptions", "RenderOptions", "Fetcher", "Document", "Section", "Block",
    "Reference", "Footnote", "to_markdown", "to_text", "to_json", "to_dict", "save_images", "ExtractionError",
    "FetchError", "SourceError",
]  # fmt: skip
