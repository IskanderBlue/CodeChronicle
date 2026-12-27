"""Query prompt/parse cache and search history models."""

from django.db import models
from django.db.models.fields.json import KeyTextTransform

from core.models.accounts import User


class QueryPrompt(models.Model):
    """
    Store versioned LLM prompts to allow cache invalidation when logic changes.
    """

    prompt_hash = models.CharField(max_length=64, unique=True, db_index=True)
    content = models.TextField()  # Full system prompt + tool definition
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"Prompt {self.prompt_hash[:8]}"

class QueryCache(models.Model):
    """
    Cache parsed LLM parameters to reduce API costs.
    """

    query_hash = models.CharField(max_length=64, unique=True, db_index=True)
    raw_query = models.TextField()
    parsed_params = models.JSONField()
    llm_model = models.CharField(max_length=50)
    prompt = models.ForeignKey(QueryPrompt, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)
    hits = models.IntegerField(default=1)
    # True when ``parsed_params["date"]`` was the LLM's "no date mentioned ->
    # use today" default (i.e. equalled today at parse time).  Such a parse is
    # only valid for that day, so the parser treats the row as stale once the
    # date rolls (see ``search.llm.llm_parser.parse_user_query``).  An explicit /
    # historical date is stable and stays cached indefinitely.
    date_is_relative = models.BooleanField(default=False)

    class Meta:
        db_table = "query_cache"
        verbose_name = "Query Cache"
        verbose_name_plural = "Query Caches"

    def __str__(self) -> str:
        return f"QueryCache({self.query_hash[:8]})"

#: What makes two searches **the same question**: the words, and the date the
#: search ran at.  The same words at two dates are two questions — asking what
#: the code said in 2005 and again in 2015 is most of what this product is for.
#:
#: ``query_date`` is an annotation, not a column; see
#: :func:`_with_question_key`.  It carries the same name the rest of the
#: product uses for this value — ``web.views.search`` reads
#: ``parsed_params["date"]`` into a context key of that name, and the
#: templates render it — because it is the same value in a different form.
QUESTION_FIELDS = ("query", "query_date")

def _with_question_key(searches: "models.QuerySet[SearchHistory]") -> "models.QuerySet[SearchHistory]":
    """Annotate the question's date so it can be selected and grouped on.

    The date lives inside the ``parsed_params`` JSON.  ``KeyTextTransform`` is
    used rather than the ``parsed_params__date`` lookup because only an
    expression can join a ``GROUP BY``; on a stored string the two return the
    same value, and a missing key gives ``None`` either way.
    """
    return searches.annotate(query_date=KeyTextTransform("date", "parsed_params"))

def question_keys(searches: "models.QuerySet[SearchHistory]") -> "models.QuerySet":
    """The distinct questions in ``searches``, as ``(words, date)`` pairs.

    ``web.middleware`` charges an anonymous reader per question, and
    ``web.views.history`` shows one card per question.  Both used to spell the
    key by hand, and each said in a comment that it agreed with the other.  If
    one key widens and the other does not, a reader is charged for a search
    they cannot find in their own history.

    **The address key is wider, and stays wider.**
    ``web.views.search._push_search_url`` also writes ``occupancy``,
    ``storeys``, ``area`` and ``area_unit``.  That is correct and must not be
    added here: the address has to reproduce the *page*, and the building
    changes the order of the results — but re-ranking one question is not
    asking a second one.
    """
    return _with_question_key(searches).values_list(*QUESTION_FIELDS).distinct()

def grouped_by_question(searches: "models.QuerySet[SearchHistory]") -> "models.QuerySet":
    """One row per question, ready for aggregates such as ``Count`` or ``Max``.

    The caller must finish with an explicit ``order_by``.  ``Meta.ordering`` is
    ``-timestamp``, which would otherwise join the ``GROUP BY`` and split every
    question into one row per run.  See :func:`question_keys` for what a
    question is.
    """
    return _with_question_key(searches).values(*QUESTION_FIELDS)

class SearchHistory(models.Model):
    """
    Track user search history for analytics and rate limiting.
    """

    # Auto pk, plugin-only — declared for Pyright.
    id: int

    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="searches",
        null=True,  # Allow anonymous searches
        blank=True,
    )
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    query = models.TextField()
    parsed_params = models.JSONField(default=dict)
    result_count = models.IntegerField(default=0)
    top_results = models.JSONField(default=list)  # Store minimal metadata for quick links
    timestamp = models.DateTimeField(auto_now_add=True)

    class Source(models.TextChoices):
        WEB = "web", "Website"
        API = "api", "Direct API"

    # Which surface ran it.  Two jobs: the API's daily quota counts these rows
    # and must not count somebody's reading on the website, and a run of
    # automated searches is only visible as such if the rows say where they
    # came from.  Defaults to the website, so every row written before this
    # field existed reads as what it was.
    source = models.CharField(
        max_length=8, choices=Source.choices, default=Source.WEB, db_index=True
    )

    class Meta:
        db_table = "search_history"
        verbose_name = "Search History"
        verbose_name_plural = "Search History"
        ordering = ["-timestamp"]
        indexes = [
            models.Index(fields=["user", "timestamp"]),
            models.Index(fields=["ip_address", "timestamp"]),
            # Serves the API quota: today's API searches for one account.
            models.Index(fields=["user", "source", "timestamp"]),
        ]

    def __str__(self):
        return f"{self.user or self.ip_address}: {self.query[:50]}"
