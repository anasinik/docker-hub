from dataclasses import dataclass, field
from datetime import datetime

from django.utils.html import escape
from django.utils.safestring import mark_safe
from elasticsearch import ApiError, BadRequestError, TransportError

from analytics.documents import LogEntry

LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")

# elasticsearch pages only through the first 10 000 hits (index.max_result_window)
MAX_RESULT_WINDOW = 10_000

# highlight matches in the message
HIGHLIGHT_START = "\ue000"
HIGHLIGHT_END = "\ue001"
HIGHLIGHT = {
    "fields": {"message": {}},
    "pre_tags": [HIGHLIGHT_START],
    "post_tags": [HIGHLIGHT_END],
    "number_of_fragments": 0,  # the whole message, not only the parts around the matches
}


class LogSearchError(Exception):
    """Elasticsearch could not run the search (unreachable, overloaded, ...)."""


class LogQueryRejected(LogSearchError):
    # Elasticsearch refused the query itself (e.g. too many clauses), trying again will not help
    pass


@dataclass(frozen=True)
class LogSearchCriteria:
    # every criterion is optional (they are combined with AND)

    after: datetime | None = None
    before: datetime | None = None
    levels: tuple[str, ...] = ()
    text: str = "" # words in the message, ranked by relevance

    def is_empty(self):
        return not (self.after or self.before or self.levels or self.text)


@dataclass(frozen=True)
class LogHit:
    timestamp: datetime | None
    level: str
    logger: str
    message: str
    exception: str = ""
    score: float | None = None
    highlighted_message: str = ""  # safe HTML: the message with <mark> around the matched words

    @classmethod
    def from_document(cls, document):
        return cls(
            timestamp=document.timestamp,
            level=document.level,
            logger=getattr(document, "logger", "") or "",
            message=getattr(document, "message", "") or "",
            exception=getattr(document, "exception", "") or "",
            score=getattr(document.meta, "score", None),
            highlighted_message=highlighted_message(document),
        )


def highlighted_message(document):
    # the highlighted message of the hit as safe HTML, "" when nothing was highlighted
    highlight = getattr(document.meta, "highlight", None)
    fragments = getattr(highlight, "message", None) if highlight else None
    if not fragments:
        return ""
    html = escape(fragments[0])
    return mark_safe(html.replace(HIGHLIGHT_START, "<mark>").replace(HIGHLIGHT_END, "</mark>"))


@dataclass(frozen=True)
class LogSearchResult:
    hits: list[LogHit] = field(default_factory=list)
    total: int = 0  # at most MAX_RESULT_WINDOW
    total_is_exact: bool = True


def build_search(criteria):
    # translate 'criteria' into an elasticsearch search over the log index

    search = LogEntry.search().params(ignore_unavailable=True)  # no index yet -> no results

    timestamp_range = {}
    if criteria.after:
        timestamp_range["gte"] = criteria.after.isoformat()
    if criteria.before:
        timestamp_range["lte"] = criteria.before.isoformat()
    if timestamp_range:
        search = search.filter("range", timestamp=timestamp_range)

    if criteria.levels:
        search = search.filter("terms", level=list(criteria.levels))

    if criteria.text:
        # every word must occur in the message (the exact phrase ranks higher)
        search = search.query(
            "bool",
            must=[{"match": {"message": {"query": criteria.text, "operator": "and"}}}],
            should=[{"match_phrase": {"message": {"query": criteria.text, "boost": 2}}}],
        )
        return search.sort("_score", {"timestamp": {"order": "desc"}}).extra(highlight=HIGHLIGHT)

    return search.sort({"timestamp": {"order": "desc"}})


def build_query_search(elasticsearch_query):
    # sorted by relevance (only message is scored), the newest first among hits with the same score
    return (
        LogEntry.search()
        .params(ignore_unavailable=True)  # no index yet -> no results
        .query(elasticsearch_query)
        .sort("_score", {"timestamp": {"order": "desc"}})
        .extra(highlight=HIGHLIGHT)
    )


def execute_page(search, page=1, per_page=50):
    # run 'search' and return one page (1-based) of its log entries
    start = (page - 1) * per_page
    end = min(start + per_page, MAX_RESULT_WINDOW)
    if page < 1 or start >= end:
        raise ValueError(f"Page {page} is outside the first {MAX_RESULT_WINDOW} results.")

    search = search[start:end].extra(track_total_hits=MAX_RESULT_WINDOW)
    try:
        response = search.execute()
    except BadRequestError as error:
        raise LogQueryRejected(str(error)) from error
    except (ApiError, TransportError) as error:
        raise LogSearchError(str(error)) from error

    total = response.hits.total
    return LogSearchResult(
        hits=[LogHit.from_document(document) for document in response],
        total=min(total.value, MAX_RESULT_WINDOW),
        total_is_exact=total.relation == "eq",
    )


def search_logs(criteria, page=1, per_page=50):
    # return one page (1-based) of log entries matching criteria (the simple search)
    return execute_page(build_search(criteria), page, per_page)


def query_logs(elasticsearch_query, page=1, per_page=50):
    # return one page (1-based) of log entries matching a query from the query builder
    return execute_page(build_query_search(elasticsearch_query), page, per_page)
