"""XML sitemaps for the public, crawlable surface.

Only free-tier content is listed.  A sitemap is a claim that the URL returns
content to an anonymous visitor; a Pro-only permalink returns the locked-edition
teaser instead, so listing one invites the crawler to index an upsell page under
a provision's title.  The scope therefore comes from :mod:`accounts.access` — the
same helper the views gate on — rather than a second hand-kept list.

One URL per provision, not one per version.  A provision's amendment chain is
many near-identical texts; submitting all of them asks the crawler to choose a
canonical page for us, and it chooses badly.  ``ProvisionSitemap`` submits the
*final* version of each provision (the highest ``version`` number, which is how
the provision read when its edition was superseded) and lets the other versions
stay reachable — and indexable — through the on-page lineage links.
"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from typing import Any

from django.contrib.sitemaps import Sitemap
from django.db.models import Exists, OuterRef, QuerySet
from django.urls import reverse

from accounts.access import free_tier_code_names
from core.models import (
    CodeEdition,
    CodeEditionProvision,
    CodeEditionProvisionVersion,
    ProvisionMapping,
    Regulation,
)
from corpus.lineage.compare import PreparedPair, is_between, subject_breaks, version_ref
from corpus.permalinks import (
    edition_chain_url,
    edition_contents_url,
    provision_permalink_url,
    regulation_url,
)


def free_tier_edition_ids() -> list[int]:
    """The primary keys of the editions in free scope.

    ``CodeEdition.code_name`` is a Python property (``code.code`` + ``_`` +
    ``edition_id``), not a column, so the tier set cannot be pushed into a
    single ``filter(...)``.  Resolving the names to pks once, here, keeps
    ``accounts.access`` the only definition of a tier while still letting the
    provision query filter in the database instead of in Python — which matters
    at sitemap scale (thousands of rows) in a way it does not on the landing
    page.
    """
    names = free_tier_code_names()
    return [
        e.pk
        for e in CodeEdition.objects.select_related("code").only(
            "edition_id", "code__code"
        )
        if e.code_name in names
    ]

#: Pages that describe the product rather than the corpus.  ``web:about`` is
#: listed instead of ``web:landing`` because the two render the same view and
#: ``/`` redirects a signed-in reader away; ``/about/`` is the stable address of
#: the explanation.  ``web:search`` is the tool itself — thin for a crawler,
#: but it is the page a brand-name search should land on.
STATIC_PAGE_NAMES: tuple[str, ...] = (
    "web:about",
    "web:search",
    "web:pricing",
    "web:data_sources",
    "web:verification_guide",
    "web:list_punctuation",
    "web:guard_height",
    "web:permit_transition",
    "web:terms_of_service",
    "web:privacy_policy",
)


class StaticViewSitemap(Sitemap):
    """The hand-written pages: what the product is, what it covers, terms."""

    changefreq = "monthly"
    priority = 0.6
    protocol = "https"

    def items(self) -> tuple[str, ...]:
        return STATIC_PAGE_NAMES

    def location(self, item: str) -> str:
        return reverse(item)


class ProvisionSitemap(Sitemap):
    """Every free-tier provision, at its final version.

    This is the corpus half of the sitemap and the reason the file exists: each
    row is a page answering "what did this provision say, and when", which is a
    question no general search engine can currently answer for a superseded
    Ontario edition.
    """

    changefreq = "yearly"
    priority = 0.8
    protocol = "https"
    limit = 5000

    def items(self) -> QuerySet[CodeEditionProvisionVersion]:
        # DISTINCT ON (provision) with a matching leading ORDER BY is the
        # Postgres way to take one row per group without a correlated subquery;
        # the ordering picks the highest version within each provision.
        #
        # Two things here are load-bearing on a one-gigabyte host, and the
        # sitemap returned 500 without them because the worker was killed:
        #
        # * ``code`` must be joined as well as ``edition``.  ``location`` reads
        #   ``edition.code_name``, which reads ``code.code``, so stopping the
        #   join at the edition costs one query per provision.
        # * ``only`` must exclude ``html``.  A version row carries the whole
        #   provision text, and a sitemap page holds ``limit`` rows in memory
        #   at once.  The sitemap needs six short columns and none of the text.
        return (
            CodeEditionProvisionVersion.objects
            .filter(provision__edition_id__in=free_tier_edition_ids())
            .select_related("provision", "provision__edition", "provision__edition__code")
            .only(
                "version",
                "effective_date",
                "provision__division",
                "provision__provision_id",
                "provision__edition__edition_id",
                "provision__edition__code__code",
            )
            .order_by("provision_id", "-version")
            .distinct("provision_id")
        )

    def location(self, item: CodeEditionProvisionVersion) -> str:
        provision = item.provision
        return provision_permalink_url(
            provision.edition.code_name,
            provision.division,
            provision.provision_id,
            item.version,
        )

    def lastmod(self, item: CodeEditionProvisionVersion) -> date | None:
        # The date the text started to read this way.  A superseded edition's
        # provisions genuinely never change again, which is exactly what we
        # want a crawler to learn.
        return item.effective_date


class RegulationSitemap(Sitemap):
    """Every regulation belonging to a free-tier edition.

    ``regulation_detail`` gates on ``edition_allowed`` and renders the
    regulation's clause text, so only free-tier editions are listed — matching
    the invariant that every URL in the sitemap serves content rather than a
    locked-edition teaser to an anonymous visitor.
    """

    changefreq = "yearly"
    priority = 0.6
    protocol = "https"

    def items(self) -> QuerySet[Regulation]:
        return (
            Regulation.objects.filter(edition_id__in=free_tier_edition_ids())
            .only("id", "reg_id", "effective_date", "filed_date")
            .order_by("effective_date", "filed_date", "pk")
        )

    def location(self, item: Regulation) -> str:
        return regulation_url(item.reg_id)

    def lastmod(self, item: Regulation) -> date | None:
        return item.effective_date or item.filed_date


class EditionContentsSitemap(Sitemap):
    """Table-of-contents pages for loaded free-tier editions."""

    changefreq = "yearly"
    priority = 0.7
    protocol = "https"

    def items(self) -> QuerySet[CodeEdition]:
        return (
            CodeEdition.objects.select_related("code")
            .filter(
                pk__in=free_tier_edition_ids(),
            )
            .filter(
                Exists(CodeEditionProvision.objects.filter(edition_id=OuterRef("pk")))
            )
            .only("id", "edition_id", "effective_date", "code__code")
            .order_by("effective_date", "pk")
        )

    def location(self, item: CodeEdition) -> str:
        return edition_contents_url(item.code_name)

    def lastmod(self, item: CodeEdition) -> date | None:
        return item.effective_date


class EditionChainSitemap(Sitemap):
    """Amendment-chain pages for loaded free-tier editions."""

    changefreq = "yearly"
    priority = 0.6
    protocol = "https"

    def items(self) -> QuerySet[CodeEdition]:
        return (
            CodeEdition.objects.select_related("code")
            .filter(pk__in=free_tier_edition_ids())
            .filter(
                Exists(Regulation.objects.filter(edition_id=OuterRef("pk")))
            )
            .only("id", "edition_id", "effective_date", "code__code")
            .order_by("effective_date", "pk")
        )

    def location(self, item: CodeEdition) -> str:
        return edition_chain_url(item.code_name)

    def lastmod(self, item: CodeEdition) -> date | None:
        return item.effective_date


@dataclass(frozen=True)
class CompareSitemapItem:
    """One bounded free-tier comparison pair for the XML sitemap."""

    url: str
    lastmod: date | None


def _compare_pair_lastmod(
    a: CodeEditionProvisionVersion,
    b: CodeEditionProvisionVersion,
) -> date | None:
    dates = [d for d in (a.effective_date, b.effective_date) if d is not None]
    return max(dates) if dates else None


class CompareSitemap(Sitemap):
    """Bounded free-tier ``/compare/`` pairs.

    Matches the reachable comparison set kept open in ``robots.txt``:
    order-normalised pairs (earlier version first) between versions of one
    provision (excluding pairs separated by an intra-edition subject break)
    plus intra-edition renumbering/move pairs where both sides are in free
    scope.  Cross-edition pairs that touch a Pro edition are excluded because
    ``/compare/`` gates both sides.
    """

    changefreq = "yearly"
    priority = 0.5
    protocol = "https"
    limit = 5000

    def items(self) -> list[CompareSitemapItem]:
        edition_ids = free_tier_edition_ids()
        if not edition_ids:
            return []

        versions = list(
            CodeEditionProvisionVersion.objects.filter(
                provision__edition_id__in=edition_ids
            )
            .select_related("provision", "provision__edition", "provision__edition__code")
            .only(
                "id",
                "provision_id",
                "version",
                "effective_date",
                "ineffective_date",
                "provision__division",
                "provision__provision_id",
                "provision__edition__edition_id",
                "provision__edition__code__code",
            )
            .order_by("provision_id", "version")
        )
        by_provision: dict[int, list[CodeEditionProvisionVersion]] = defaultdict(list)
        for v in versions:
            by_provision[v.provision_id].append(v)

        breaks = subject_breaks(by_provision.keys())
        seen_urls: set[str] = set()
        entries: list[CompareSitemapItem] = []

        def _add_pair(
            first: CodeEditionProvisionVersion,
            second: CodeEditionProvisionVersion,
        ) -> None:
            earlier, later = sorted(
                (first, second),
                key=lambda v: (v.effective_date or date.min, v.version),
            )
            url = PreparedPair(version_ref(earlier), version_ref(later)).url
            if url not in seen_urls:
                seen_urls.add(url)
                entries.append(
                    CompareSitemapItem(
                        url=url,
                        lastmod=_compare_pair_lastmod(earlier, later),
                    )
                )

        for provision_pk, chain in by_provision.items():
            if len(chain) < 2:
                continue
            prov_breaks = breaks.get(provision_pk, set())
            for i in range(len(chain)):
                for j in range(i + 1, len(chain)):
                    if not is_between(prov_breaks, chain[i].version, chain[j].version):
                        _add_pair(chain[i], chain[j])

        # Intra-edition moves (e.g. O. Reg. 205/08 renumbering 3.2.6.8. -> 3.2.6.4.).
        # Both sides sit in free scope; cross-edition mappings touch Pro editions
        # and are excluded so anonymous crawlers never hit locked teasers.
        intra_mappings = (
            ProvisionMapping.objects.filter(
                old_provision__edition_id__in=edition_ids,
                new_provision__edition_id__in=edition_ids,
                introduced_by_version__isnull=False,
            )
            .exclude(mapping_type=ProvisionMapping.MappingType.REPLACED)
            .select_related(
                "introduced_by_version__provision__edition__code",
            )
            .only(
                "old_provision_id",
                "new_provision_id",
                "introduced_by_version__id",
                "introduced_by_version__provision_id",
                "introduced_by_version__version",
                "introduced_by_version__effective_date",
                "introduced_by_version__ineffective_date",
                "introduced_by_version__provision__division",
                "introduced_by_version__provision__provision_id",
                "introduced_by_version__provision__edition__edition_id",
                "introduced_by_version__provision__edition__code__code",
            )
        )
        for mapping in intra_mappings:
            if mapping.old_provision_id == mapping.new_provision_id:
                continue
            target = mapping.introduced_by_version
            if target is None:
                continue
            old_chain = by_provision.get(mapping.old_provision_id, [])
            if not old_chain:
                continue
            # Prefer the version that ended on the move date, else the latest
            # version that started before the move date.
            source = next(
                (v for v in reversed(old_chain) if v.ineffective_date == target.effective_date),
                None,
            ) or next(
                (v for v in reversed(old_chain) if v.effective_date < target.effective_date),
                None,
            )
            if source is not None:
                _add_pair(source, target)

        return entries

    def location(self, item: CompareSitemapItem) -> str:
        return item.url

    def lastmod(self, item: CompareSitemapItem) -> date | None:
        return item.lastmod


#: Handed to ``django.contrib.sitemaps.views.sitemap`` in the URLconf.
SITEMAPS: dict[str, Any] = {
    "pages": StaticViewSitemap,
    "provisions": ProvisionSitemap,
    "regulations": RegulationSitemap,
    "editions": EditionContentsSitemap,
    "chains": EditionChainSitemap,
    "comparisons": CompareSitemap,
}
