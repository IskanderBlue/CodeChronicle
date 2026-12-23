"""The name of a regulation in a template (:mod:`core.regulation_citation`)."""

from django import template

from core.regulation_citation import regulation_citation

register = template.Library()


@register.filter(name="reg_citation")
def reg_citation_filter(reg_id: str) -> str:
    """Usage: ``{{ regulation.reg_id|reg_citation }}`` gives ``O. Reg. 350/06``."""
    return regulation_citation(reg_id)
