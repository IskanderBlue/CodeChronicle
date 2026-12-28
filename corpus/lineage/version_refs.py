"""Version reference parsing, formatting, resolution, and prepared pairs."""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from urllib.parse import quote

from django.db.models import Q
from django.urls import reverse

from core.models import CodeEditionProvisionVersion

_VERSION_SEGMENT_RE = re.compile(r"^v(\d+)$")


@dataclass(frozen=True)
class VersionRef:
    """The four things a reference names.  ``division`` is "" when absent."""

    code_edition: str
    division: str
    provision_id: str
    version: int

    @property
    def path(self) -> str:
        """The reference string — the exact inverse of the parser."""
        parts = [self.code_edition]
        if self.division:
            parts.append(self.division)
        parts.extend([self.provision_id, f"v{self.version}"])
        return "/".join(parts)


def parse_version_ref(raw: str | None) -> VersionRef | None:
    """Parse ``OBC_2006/B/3.2.5.7./v0`` into a :class:`VersionRef`.

    Returns ``None`` for anything malformed.  A provision id contains dots but
    never a slash, so splitting on ``/`` is safe.
    """
    if not raw:
        return None
    parts = [p for p in raw.strip("/").split("/") if p]
    if len(parts) == 4:
        code_edition, division, provision_id, version_part = parts
    elif len(parts) == 3:
        code_edition, provision_id, version_part = parts
        division = ""
    else:
        return None
    match = _VERSION_SEGMENT_RE.match(version_part)
    if match is None:
        return None
    return VersionRef(code_edition, division, provision_id, int(match.group(1)))


def version_ref(version: CodeEditionProvisionVersion) -> VersionRef:
    """The reference that names ``version``."""
    provision = version.provision
    return VersionRef(
        provision.edition.code_name,
        provision.division,
        provision.provision_id,
        version.version,
    )


def _named_by(ref: VersionRef) -> Q:
    code, _, edition_id = ref.code_edition.partition("_")
    return Q(
        provision__edition__code__code=code,
        provision__edition__edition_id=edition_id,
        provision__division=ref.division,
        provision__provision_id=ref.provision_id,
        version=ref.version,
    )


def resolve_version_ref(ref: VersionRef) -> CodeEditionProvisionVersion | None:
    """Look up the version a reference names, or ``None``."""
    return (
        CodeEditionProvisionVersion.objects
        .select_related("provision__edition__code")
        .filter(_named_by(ref))
        .first()
    )


def resolve_version_refs(
    refs: Iterable[VersionRef],
) -> dict[VersionRef, CodeEditionProvisionVersion]:
    """The versions of many references, in one query and without their text.

    An unknown reference is left out.
    """
    wanted = Q()
    for ref in refs:
        wanted |= _named_by(ref)
    if not wanted:
        return {}
    return {
        version_ref(version): version
        for version in CodeEditionProvisionVersion.objects
        .select_related("provision__edition__code").defer("html").filter(wanted)
    }


def compare_url(a: str, b: str) -> str:
    """``/compare/?a=…&b=…`` with the two reference paths left readable.

    Slashes and dots are legal in a query value, and the whole point of
    reusing the permalink form is that a reader can read the URL and build
    one by hand.  Percent-encoding them would parse identically and read
    like an internal id.

    A space is not legal, and a container has one (``OBC_2006/B/Part 9/v0``).
    A browser corrects it in a link, but a sitemap must hold a valid address.
    """
    return f"{reverse('web:compare')}?a={quote(a, safe='/()')}&b={quote(b, safe='/()')}"


@dataclass(frozen=True)
class PreparedPair:
    """The comparison a "Compare versions" control opens."""

    a: VersionRef
    b: VersionRef
    #: The counterpart sits in an edition this reader cannot open, so the
    #: control upsells to pricing instead of leading to a 403.  Only a lineage
    #: rung can set this; the same-edition rungs stay inside the edition the
    #: reader is already reading.
    locked: bool = False

    @property
    def url(self) -> str:
        """The address of the comparison.  See :func:`compare_url`."""
        return compare_url(self.a.path, self.b.path)
