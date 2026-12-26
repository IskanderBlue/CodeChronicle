# Interactive-element affordances

Every clickable text element uses one of the shared affordance roles below —
never a hand-copied Tailwind utility string. The classes are defined in
`templates/base.html`'s inline always-present `<style>` block (not Tailwind
utilities, which get purged), and all colours are role tokens, so light and
dark themes resolve automatically. All roles share one `:focus-visible` ring.

| Class | Role | Treatment |
|---|---|---|
| `.ui-link` | inline prose link | solid underline, accent, hover deepens |
| `.ui-cite` | quiet metadata-citation link | faint 35% underline at rest, strengthens on hover |
| `.ui-action` | interactive mono/uppercase label | dotted underline + `.ui-caret` (rotates on `[aria-expanded="true"]`) + optional `.ui-hint` |
| `.ui-btn` | primary filled action | accent bg, Inter Tight 600 |
| `.ui-btn-ghost` | bordered/chip action | frame + hover only; **type-agnostic** (inherits font/case) |

## The governing rule

**No interactive text may rely on colour alone at rest.** Variety of weight is
fine (hierarchy); ambiguity — a hidden or false affordance — is the enemy. An
accent-coloured label with only a hover-state underline is indistinguishable
from a static accent heading; give it a persistent at-rest signal (underline,
caret, glyph, or frame).

## Valid idioms outside the taxonomy

Not every clickable must carry a `.ui-*` class, provided it has its own
non-colour at-rest signal:

- **Footer chrome** — muted (`text-ink-3`, no accent) with a persistent faint
  underline.
- **Muted helper toggles** — e.g. the search "How it works" `?`/`–` toggle:
  `text-ink-3` plus a glyph is a non-colour signal.
- **Structural full-card / row clickables** — history cards, the result
  accordion row toggle, the mobile "previous version" disclosure. These are
  layout components with their own borders, not text/button roles.
- **BYOD PDF toolbar** — a self-consistent outline-accent cluster behind the
  open-fate BYOD feature (`tasks/n-byod-pdf-viewer-fate.md`); move it to
  `.ui-btn-ghost` + an outline-accent variant if that feature ships.

## Fonts, colours and lines

These rules come from the design handoff of May 2026. They apply to each
surface, not only to clickable text. The values of the tokens are in
`templates/base.html`.

### Fonts

| Font | Use |
|---|---|
| Source Serif 4 | The legal text, headings, titles, questions and results |
| Inter Tight | Buttons, navigation and other controls |
| JetBrains Mono | Dates, provision numbers, regulation numbers, edition codes, citations and small uppercase labels |

- Set a date or a code in the mono font also inside a sentence. For plain text
  from Python, use the `mono_refs` filter (`web/templatetags/permit_tags.py`).
- Exception: the attestation band sets its dates in the serif font.

### Colours

Name a colour by its role, never by its hue. Use a token, never a literal value.

| Token | Meaning |
|---|---|
| `--secondary` | The answer of the system, and the one accent (oxblood, or teal in the dark theme) |
| `--highlight` | What the reader brought to the search (ink, or amber in the dark theme) |
| `--strike`, `--insert` | Deleted text and inserted text of an amendment. Only there |
| `--known`, `--open` | In the permit check: a fact that the reader gave (the accent, because the way leads to the result), and a fact that is not known (a neutral, because this is not a warning) |

- One colour has one meaning. Before you add a colour, compare it with each
  token above, in both themes. Two similar shades are one colour to a reader.
- Do not use a colour alone to show a state. A dashed line shows a fact that is not known.

### Lines

- Do not use a shadow. A line shows the edge of a panel, a modal or a popover. A
  modal also has a dark backdrop.
- Do not use round corners. A dot is the exception.
- Use `.ui-caret` for a control that opens something. Do not use a "▾" character.

Origin and migration history: `tasks/complete/interactive-element-taxonomy.md`.
