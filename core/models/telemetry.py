"""Engagement events, edition requests, feedback, auth audit, reading ledger, and backups."""


from django.db import models
from django.utils import timezone

from core.models.accounts import User
from core.models.search import SearchHistory
from data.regulation_citation import regulation_citation


class EngagementEvent(models.Model):
    """Append-only log of what users *do with* results — the engagement
    counterpart to ``SearchHistory`` (which only records search inputs).

    One row per tracked interaction: opening a provision version from the
    search viewer, landing on a regulation or provision permalink, or
    following a result link out (external source, PDF download).  Writes are
    best-effort and must never break the page or the search — see
    ``telemetry.events.record_event``.

    ``object_id`` is intentionally a loose integer, **not** a ``ForeignKey``:
    events outlive the rows they point at (``load_edition`` replaces
    provision/version pks wholesale on reload), and an analytics log should
    not cascade-delete or block deletes.  Resolve targets at report time and
    tolerate misses.
    """

    # Auto pk + FK id-shadow, plugin-only — declared for Pyright.
    id: int
    search_id: int | None

    class EventType(models.TextChoices):
        PROVISION_VERSION_VIEW = "provision_version_view", "Provision version view"
        REGULATION_VIEW = "regulation_view", "Regulation view"
        RESULT_LINK_CLICK = "result_link_click", "Result link click"
        # A free-tier user met the content gate: they asked for something (or
        # were shown that something exists) that their tier can't open.  The
        # conversion signal — every other event type records value delivered,
        # this one records value withheld.  ``context.surface`` distinguishes
        # an explicit attempt on a known target (permalink / regulation_detail
        # / edition_chain / search_viewer) from an impression (search_results,
        # where the user only saw a locked count).
        LOCKED_CONTENT_VIEW = "locked_content_view", "Locked content view"
        # A reader opened /compare/ on two versions that both resolved and
        # both passed the gate.  Recorded separately from
        # PROVISION_VERSION_VIEW because a comparison is not two views: it is
        # the question the product exists to answer, and the one a reader
        # cannot answer with two browser tabs.  ``context.cross_edition`` is
        # the split that matters — a cross-edition comparison needs Pro on at
        # least one side, so it is the value the price buys.
        VERSION_COMPARISON = "version_comparison", "Version comparison"
        # An anonymous visitor asked for a search after spending the day's
        # allowance.  The other gate event (LOCKED_CONTENT_VIEW) records
        # content withheld; this one records the *search* withheld, and it is
        # the only record that the block happened at all — the middleware
        # returns 429 before any SearchHistory row is written, so without this
        # row a blocked visitor is indistinguishable from one who left.
        RATE_LIMIT_BLOCK = "rate_limit_block", "Rate limit block"
        # A reader took something out of the product and put it in their own
        # work.  ``context.kind`` is one of citation / provision_pdf /
        # results_csv / comparison_pdf / flowchart_pdf, and the citation kind also carries
        # ``context.format``.  All four exports were built at once because we
        # could not guess which one a consultant reaches for, and asking
        # produces an opinion rather than a measurement — so the kind is the
        # measurement, and an export nobody uses is removed rather than
        # defended (``tasks/b-provision-exports.md``).
        EXPORT = "export", "Export"
        # An API account ran past its daily search allowance and was made
        # to wait.  It still gets every answer — the allowance is a throttle,
        # not a wall (web.api.auth) — so this is not a gate event and must not
        # join RATE_LIMIT_BLOCK's conversion denominator, which counts
        # value withheld.  It records that the line was crossed, and it is
        # what makes the operator notice fire once a day rather than once
        # a search.  ``context`` carries searches_today and delay_seconds.
        API_THROTTLE = "api_throttle", "API throttle"

    user = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        related_name="engagement_events",
        null=True,  # Anonymous engagement and preserve telemetry on user deletion
        blank=True,
    )
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    event_type = models.CharField(max_length=40, choices=EventType.choices)
    # Model label of the target (e.g. "CodeEditionProvisionVersion"), kept as
    # a plain string so the table stays generic across target types.
    object_type = models.CharField(max_length=50, blank=True, default="")
    object_id = models.BigIntegerField(null=True, blank=True)
    # The search this engagement came from, when known — lets us compute
    # click-through rate per query.  SET_NULL so pruning history never drops
    # the engagement record.
    search = models.ForeignKey(
        SearchHistory,
        on_delete=models.SET_NULL,
        related_name="engagement_events",
        null=True,
        blank=True,
    )
    # Free-form target detail (provision_id, division, reg_id, query_date,
    # source surface, …) so reports don't need to re-resolve object_id.
    context = models.JSONField(default=dict, blank=True)
    timestamp = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "engagement_events"
        verbose_name = "Engagement Event"
        verbose_name_plural = "Engagement Events"
        ordering = ["-timestamp"]
        indexes = [
            models.Index(fields=["event_type", "timestamp"]),
            models.Index(fields=["object_type", "object_id"]),
            models.Index(fields=["search"]),
            models.Index(fields=["user", "event_type", "timestamp"]),
        ]

    def __str__(self):
        who = self.user or self.ip_address or "anon"
        return f"{who}: {self.event_type} {self.object_type}#{self.object_id}"

class EditionRequest(models.Model):
    """A visitor telling us which code or edition they need.

    The demand log.  Every other table here records what the corpus *has*;
    this one records what a real reader came looking for and did not find,
    which is the only evidence we have for what to ingest next.

    ``code_text`` is deliberately free text, not a choice list.  A visitor who
    types "Alberta 2014" or "the 1990 OBC" has told us the useful thing, and a
    dropdown of what we already carry cannot capture a request for what we do
    not.  Normalising it is a reporting problem, not an input problem — see
    [[feedback_clean_data]] for why we still do not transform it on the way in.

    ``email`` is optional on purpose.  The need is the valuable field; the
    address is a bonus.  Requiring it would lose the visitor who will not give
    one, and with them the only signal that the edition matters at all.
    """

    # Auto pk + FK id-shadow, plugin-only — declared for Pyright.
    id: int
    search_id: int | None

    class Surface(models.TextChoices):
        LANDING = "landing", "Landing page"
        RATE_LIMIT = "rate_limit", "Rate-limit teaser"
        SEARCH = "search", "Search page"

    #: What they asked for, in their own words.
    code_text = models.CharField(max_length=200)
    email = models.EmailField(blank=True, default="")
    user = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        related_name="edition_requests",
        null=True,
        blank=True,
    )
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    #: Which page the ask came from — a request typed after a search was
    #: withheld means something different from one typed on the front page.
    surface = models.CharField(
        max_length=20, choices=Surface.choices, default=Surface.LANDING
    )
    #: The search that preceded the ask, when there was one.  SET_NULL so
    #: pruning history never drops the demand record.
    search = models.ForeignKey(
        SearchHistory,
        on_delete=models.SET_NULL,
        related_name="edition_requests",
        null=True,
        blank=True,
    )
    created_at = models.DateTimeField(auto_now_add=True)

    #: When we last wrote to this address about this request.  Null means we
    #: never have.
    notified_at = models.DateTimeField(null=True, blank=True)
    #: Every edition we have announced to this row, by the label the sender
    #: typed.  A **list**, not one label: ``code_text`` is free text and a
    #: reader may name two editions in it, so a single stamp would spend the
    #: row on the first one and the second would never be announced.  It is
    #: also what makes a re-run safe — the send skips a row that already holds
    #: the label, so a failure part-way through can be re-run without writing
    #: to the people it already reached.
    notified_about = models.JSONField(default=list, blank=True)

    class Meta:
        db_table = "edition_requests"
        verbose_name = "Edition Request"
        verbose_name_plural = "Edition Requests"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["created_at"]),
            models.Index(fields=["surface", "created_at"]),
        ]

    def __str__(self) -> str:
        who = self.email or (self.user.email if self.user else self.ip_address or "anon")
        return f"{who} wants {self.code_text}"

class ProvisionFeedback(models.Model):
    """A reader telling us that a specific text on this site is wrong.

    Free for everybody — anonymous, free and Pro alike.  A reader who reports a
    discrepancy is doing our verification for us, and a product that invites
    correction reads as more trustworthy than one that does not.  That is the
    same argument the Sources page and the verification-rail guide already make.

    **The target is text, never a ForeignKey.**  ``load_edition`` replaces
    provision and version primary keys wholesale on reload, so a report keyed
    on a pk would point at a different provision — or nothing — after the next
    load.  The natural key (edition, division, provision id, version) survives
    that, and is also what a permalink is built from, so the triage queue can
    link straight back to what the reader was looking at.  This is the same
    reasoning ``EngagementEvent.object_id`` already uses.

    Two target shapes, because two kinds of page carry a claim a reader can
    dispute.  A provision report names the provision and its version.  A
    regulation report names ``reg_id`` instead, since a regulation page shows
    a whole instrument and no single provision.  Exactly one shape is filled;
    ``web.views.feedback`` refuses a submission with neither.
    """

    # Auto pk, plugin-only — declared for Pyright.
    id: int

    class Surface(models.TextChoices):
        PERMALINK = "permalink", "Provision permalink"
        SEARCH = "search", "Search result"
        REGULATION = "regulation", "Regulation detail"

    class Status(models.TextChoices):
        NEW = "new", "New"
        REVIEWED = "reviewed", "Reviewed"
        FIXED = "fixed", "Fixed"
        NOT_A_DEFECT = "not_a_defect", "Not a defect"

    #: Edition name in the permalink's own form, e.g. "OBC_2006".
    code_edition = models.CharField(max_length=50)
    #: Bare division letter, "" for a division-less code.  Same convention as
    #: everywhere else in the corpus.
    division = models.CharField(max_length=10, blank=True, default="")
    provision_id = models.CharField(max_length=50, blank=True, default="")
    version = models.IntegerField(null=True, blank=True)
    #: Regulation number ("350/06") for a regulation-page report.  The number,
    #: not the row pk, for the reload reason above.
    reg_id = models.CharField(max_length=50, blank=True, default="")

    #: What the reader says is wrong.  The whole point of the record.
    note = models.TextField()
    #: Optional.  A report we cannot answer is still a useful report, and
    #: requiring an address would lose the reader who will not give one.
    email = models.EmailField(blank=True, default="")
    user = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        related_name="provision_feedback",
        null=True,
        blank=True,
    )
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    surface = models.CharField(
        max_length=20, choices=Surface.choices, default=Surface.PERMALINK
    )
    created_at = models.DateTimeField(auto_now_add=True)

    #: Triage state.  A report with no queue becomes a table nobody opens, so
    #: the status is part of the feature, not a later addition.
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.NEW
    )
    #: Our note back to ourselves — what we found, what we changed.
    resolution = models.TextField(blank=True, default="")

    class Meta:
        db_table = "provision_feedback"
        verbose_name = "Provision Feedback"
        verbose_name_plural = "Provision Feedback"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["created_at"]),
            models.Index(fields=["status", "created_at"]),
            models.Index(fields=["code_edition", "provision_id"]),
        ]

    def __str__(self) -> str:
        who = self.email or (self.user.email if self.user else self.ip_address or "anon")
        return f"{who}: {self.target_ref} looks wrong"

    @property
    def target_ref(self) -> str:
        """The target as a reader would name it."""
        if self.reg_id:
            return f"{self.code_edition} · {regulation_citation(self.reg_id)}"
        parts = [self.code_edition]
        if self.division:
            parts.append(f"Div {self.division}")
        parts.append(self.provision_id)
        if self.version is not None:
            parts.append(f"v{self.version}")
        return " · ".join(parts)

class AuthEvent(models.Model):
    """Append-only security audit log of authentication outcomes.

    The security counterpart to ``SearchHistory``/``EngagementEvent`` (which
    record *content* access): one row per login, logout, or failed login, so a
    credential-stuffing run or a successful break-in leaves a queryable trail
    (failed-attempt rate per IP/email, last successful login per user).  This is
    the application-layer access log; it does **not** see direct database access
    that bypasses Django — see ``docs/security/breach-response-plan.md``.

    Writes are best-effort and must never block authentication — see
    ``accounts.signals.auth_audit``.  ``user`` is ``SET_NULL`` so the trail outlives the
    account, and a failed attempt has no user at all, so the attempted
    identifier is kept separately in ``email``.
    """

    # Auto pk, plugin-only — declared for Pyright.
    id: int

    class EventType(models.TextChoices):
        LOGIN = "login", "Login"
        LOGOUT = "logout", "Logout"
        LOGIN_FAILED = "login_failed", "Login failed"

    user = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        related_name="auth_events",
        null=True,
        blank=True,
    )
    # The identifier presented at the attempt — always set for failures (where
    # there is no user) and mirrored for successes so a row reads on its own.
    email = models.CharField(max_length=254, blank=True, default="")
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    event_type = models.CharField(max_length=20, choices=EventType.choices)
    timestamp = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "auth_events"
        verbose_name = "Auth Event"
        verbose_name_plural = "Auth Events"
        ordering = ["-timestamp"]
        indexes = [
            models.Index(fields=["event_type", "timestamp"]),
            models.Index(fields=["ip_address", "timestamp"]),
            models.Index(fields=["email", "timestamp"]),
        ]

    def __str__(self):
        who = self.email or (self.user.email if self.user else "?")
        return f"{who}: {self.event_type}"

class ProvisionFetch(models.Model):
    """One row per (account, provision version) ever delivered to that account.

    Both surfaces write here: ``/api/provision`` and every website page that
    renders a body.  ``source`` says which one first delivered it.

    A ledger of *coverage*, not of traffic.  Volume cannot tell a busy
    subscriber from somebody copying the corpus — a heavy working day and the
    whole corpus are the same order of magnitude.  What separates them is
    novelty.  Somebody recording the corpus almost never fetches the same
    provision twice, and their share of it climbs in a straight line.  A
    consultant returns again and again to the provisions their practice turns
    on, so most of their fetches are repeats and their coverage flattens out
    at a few percent.

    That signal only exists because the text leaves in countable pieces.  While
    a search answered with a hundred texts at once, nothing here could say
    which provisions an account had taken.

    **The target is text, never a ForeignKey**, for the reason
    ``ProvisionFeedback`` gives: ``load_edition`` replaces every provision and
    version primary key on reload, and a ledger that reset on a data load would
    report every returning reader as a new recorder.

    This is a record to read, not an alarm and not a limit.  Nothing here
    refuses a request.

    **Retention policy (``on_delete=CASCADE``):** intentionally cascades on
    account deletion for GDPR/erasure compliance.  Unlike ``EngagementEvent``
    (which preserves anonymized telemetry rows via ``SET_NULL``),
    ``ProvisionFetch``, ``SearchHistory``, and ``ApiKey`` cascade so per-account
    reading records, query text, and free-text key names are erased with the
    account.
    """

    # Auto pk + FK id-shadow, plugin-only — declared for Pyright.
    id: int
    user_id: int

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="provision_fetches")
    #: Edition name in the permalink's own form, e.g. "OBC_2006".
    code_edition = models.CharField(max_length=50)
    #: Bare division letter, "" for a division-less code.
    division = models.CharField(max_length=10, blank=True, default="")
    provision_id = models.CharField(max_length=50)
    version = models.IntegerField()

    class Source(models.TextChoices):
        WEB = "web", "Website"
        API = "api", "Direct API"

    # Which surface **first** delivered this text to this account.
    #
    # First, not latest, because the row's identity is the text and its date is
    # ``first_fetched_at`` — the surface belongs with the moment the account
    # acquired it.  Overwriting it on every repeat would make the field mean
    # "where was this account last seen", which no reading here asks for.
    #
    # **No default, and the database enforces it** (see the check constraint
    # below).  Every write site names the surface.  A default is how a website
    # read gets filed as an API read and nobody notices; the two populations
    # behave differently enough that a curve drawn across both is a curve over
    # a population that does not exist.  Website rows arrive in bulk from one
    # page render, so read *coverage* for them and never ``new_share``.
    #
    # Leaving the default off is **not** sufficient on its own.  Django gives a
    # non-null CharField an implicit ``""``, so a caller that forgets this field
    # writes an empty string and the row then counts as neither surface — the
    # silent miscount the rule exists to prevent, arriving by another door.
    # ``choices`` does not help either: it is checked by ``full_clean``, which
    # ``save`` does not call.  The constraint is the part that holds.
    source = models.CharField(max_length=8, choices=Source.choices, db_index=True)

    #: How many times this account has been given this exact text.  A high
    #: number is the ordinary shape of real use.
    fetch_count = models.PositiveIntegerField(default=1)
    #: When it first became new to this account.  Counting these per day is
    #: what makes a straight line visible.
    first_fetched_at = models.DateTimeField(default=timezone.now)
    last_fetched_at = models.DateTimeField(default=timezone.now)


    class Meta:
        db_table = "provision_fetches"
        verbose_name = "Provision Fetch"
        verbose_name_plural = "Provision Fetches"
        ordering = ["-last_fetched_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["user", "code_edition", "division", "provision_id", "version"],
                name="unique_provision_fetch_per_user",
            ),
            # A row must say which surface delivered it.  Without this the
            # implicit empty string passes, and the row is counted by neither
            # ``web_held`` nor ``api_held`` — a loss that shows up as an
            # account reading less than it did.
            models.CheckConstraint(
                condition=models.Q(source__in=["web", "api"]),
                name="provision_fetch_names_its_surface",
            ),
        ]
        indexes = [
            # Serves both readings: what an account has taken in total, and
            # what became new to it in a period.
            models.Index(fields=["user", "first_fetched_at"]),
            models.Index(fields=["user", "last_fetched_at"]),
            # The per-surface readings, which are the only correct ones now
            # that both surfaces write here.
            models.Index(fields=["user", "source", "first_fetched_at"]),
            # Standalone timestamp indexes for global window scans (insights,
            # ledger health, and retention purges).
            models.Index(fields=["last_fetched_at"]),
            models.Index(fields=["first_fetched_at"]),
        ]

    def __str__(self) -> str:
        return f"{self.user.email}: {self.code_edition} {self.provision_id} v{self.version}"

class BackupRun(models.Model):
    """One row per ``manage.py backup_userdata`` run, successful or not.

    The backup runs unattended on a timer, and a backup nobody looks at is a
    backup nobody knows is broken.  Two failures are possible and they need
    different detectors: a run that *fails* exits non-zero, and a run that
    *never happens* produces no signal at all.  A row here answers the first
    directly and the second by its absence — ``/insights/`` reads the newest
    row's age, so silence shows as a stale timestamp rather than as nothing.

    This is the record, not the alarm.  The alarm is the dead-man's switch
    (``BACKUP_HEALTHCHECK_URL``), which lives off this machine and so still
    fires when the database this table is in cannot be reached at all.

    ``kind`` matters: a ``--dest`` drill writes a local file and uploads
    nothing, so counting it as a backup would let a run of drills hide the fact
    that no off-host copy exists.

    Rows are tiny and this table is *not* in ``CORPUS_TABLES``, so the backup
    backs up its own history.
    """

    # Auto pk, plugin-only — declared for Pyright.
    id: int

    class Kind(models.TextChoices):
        UPLOAD = "upload", "Uploaded off-host"
        LOCAL = "local", "Local drill"

    started_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.UPLOAD)
    succeeded = models.BooleanField(default=False)
    # The R2 key, or the local path for a drill.  Text, never a reference to
    # anything: the object it names is deliberately outside this database.
    location = models.TextField(blank=True, default="")
    size_bytes = models.BigIntegerField(null=True, blank=True)
    # Empty on success.  Holds the CommandError text otherwise, which is what
    # tells you whether pg_dump, age or the upload was the step that broke.
    error = models.TextField(blank=True, default="")

    class Meta:
        db_table = "backup_runs"
        verbose_name = "Backup Run"
        verbose_name_plural = "Backup Runs"
        ordering = ["-started_at"]
        indexes = [
            models.Index(fields=["kind", "succeeded", "-started_at"]),
        ]

    def __str__(self):
        state = "ok" if self.succeeded else "FAILED"
        return f"{self.started_at:%Y-%m-%d %H:%M}Z {self.kind} {state}"
