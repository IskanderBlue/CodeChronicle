import glob
import json
import logging
import os

from data.synonyms import SYNONYMS

logger = logging.getLogger(__name__)


def is_searchable_keyword(kw: str) -> bool:
    """Vocabulary admission policy for a producer-emitted keyword key.

    Plain words must be purely alphabetic (drops bare numbers and page/figure
    noise like ``12a``).  Hyphenated keys are admitted when every hyphen-joined
    part is alphanumeric and at least one letter appears anywhere — this is
    what lets objective codes and standard designations (``a101-m``,
    ``f03-os1-dot-2``, appendix refs like ``a-1``) into VALID_KEYWORDS so the
    parser can emit them and ``has_key`` can match them exactly, per the
    decision in tasks/complete/keyword-vocabulary-hyphen-filter.md.  Producer
    keys never contain spaces (the CCM tokenizer splits on every
    non-``[a-z0-9-]`` character), so no phrase branch exists.
    """
    if "-" in kw:
        parts = kw.split("-")
        return all(p.isalnum() for p in parts) and any(c.isalpha() for c in kw)
    return kw.isalpha()


def extract_keywords(
    maps_dir: str | None = None,
    output_path: str | None = None,
) -> None:
    # Path to the neighboring CodeChronicleMapping repo
    resolved_maps_dir = (
        os.path.abspath(maps_dir)
        if maps_dir is not None
        else os.path.abspath(os.path.join("..", "CodeChronicleMapping", "data", "outputs"))
    )
    map_files = sorted(glob.glob(os.path.join(resolved_maps_dir, "*.json")))
    if not map_files:
        raise FileNotFoundError(f"No edition map JSON files found in {resolved_maps_dir}")

    # Seed the vocabulary with both sides of every synonym pair, so a user's
    # query term survives expansion even when the corpus never uses it.
    common_synonyms = set()
    for key, vals in SYNONYMS.items():
        common_synonyms.add(key.lower())
        for v in vals:
            common_synonyms.add(v.lower())

    keywords = set(common_synonyms)

    logger.info("Processing %d map files...", len(map_files))

    for map_file in map_files:
        with open(map_file, "r", encoding="utf-8") as f:
            data = json.load(f)
        # keyword_counts lives on each provision *version* (tables carry
        # none) — the same per-version dicts the search engine's has_key
        # filter queries, so the vocabulary and the index can't skew.
        for provision in data.get("provisions", []):
            for version in provision.get("versions", []):
                for kw in version.get("keyword_counts") or {}:
                    if isinstance(kw, str) and len(kw) > 2:
                        keywords.add(kw.lower())

    filtered_keywords = sorted(kw for kw in keywords if is_searchable_keyword(kw))

    # Write to data/keywords.py
    resolved_output = output_path or os.path.join("data", "keywords.py")
    output_dir = os.path.dirname(resolved_output)
    if output_dir:
        os.makedirs(output_dir, exist_ok=True)

    with open(resolved_output, "w", encoding="utf-8") as f:
        f.write('"""\nAuto-generated building code keywords derived from map files.\n"""\n\n')
        f.write("VALID_KEYWORDS = [\n")
        for kw in filtered_keywords:
            f.write(f"    {repr(kw)},\n")
        f.write("]\n")

    logger.info("Extracted %d keywords to %s", len(filtered_keywords), resolved_output)


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    extract_keywords()
