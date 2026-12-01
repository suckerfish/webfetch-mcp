"""Pydantic response models for web fetch operations."""

from pydantic import BaseModel


class FetchMetadata(BaseModel):
    title: str | None = None
    author: str | None = None
    date: str | None = None
    sitename: str | None = None
    url: str


class FetchResult(BaseModel):
    content: str
    metadata: FetchMetadata
    output_format: str  # "markdown" | "txt" | "html"
    total_length: int = 0
    offset: int = 0
    next_offset: int | None = None  # Pass as `offset` to get the next chunk. None: no more.


class RawFetchResult(BaseModel):
    html: str
    status_code: int
    url: str
    content_length: int
    offset: int = 0
    next_offset: int | None = None
