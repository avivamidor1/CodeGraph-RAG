"""The UI's look: a high-contrast dark theme, Inter for text, JetBrains Mono for code.

Every color sits in one place (``PALETTE``) and reaches the page as CSS variables, so the
page's own code names roles (``cg-muted``, ``cg-cite``), not colors. Text colors were picked
for contrast on their backgrounds (WCAG AA or better): body text #E6EDF3 on #0B0F17 is about
16:1, muted text #A3B1C2 on the card color about 8:1, citation blue #7DD3FC on its chip
about 9:1, and the source panel's highlighted lines keep the full text color on a dim amber.

The fonts come from Google Fonts with a system fallback (``font-display: swap``): with no
network the page renders in the system's sans-serif and monospace fonts. A production image
can serve the font files itself (10.10).
"""

from nicegui import ui

PALETTE = {
    "bg": "#0B0F17",  # page
    "surface": "#121826",  # cards, header, footer, source panel
    "surface_2": "#1A2233",  # inline code, chips, inputs
    "border": "#263247",
    "text": "#E6EDF3",
    "muted": "#A3B1C2",
    "accent": "#38BDF8",  # buttons, links, focus
    "cite": "#7DD3FC",  # citation chips and cited paths
    "cite_bg": "#0E2A3B",
    "ok": "#22C55E",
    "warn": "#F59E0B",
    "bad": "#F87171",
    "neutral": "#64748B",
    "highlight_bg": "#3A2F0B",  # source lines the answer cites
    "highlight_bar": "#FACC15",
}

FONTS = (
    '<link rel="preconnect" href="https://fonts.googleapis.com">'
    '<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>'
    '<link rel="stylesheet" href="https://fonts.googleapis.com/css2?'
    'family=Inter:wght@400;500;600&family=JetBrains+Mono:wght@400;500&display=swap">'
)

SANS = "'Inter', ui-sans-serif, system-ui, -apple-system, 'Segoe UI', sans-serif"
MONO = "'JetBrains Mono', ui-monospace, SFMono-Regular, Menlo, Consolas, monospace"


def _css() -> str:
    p = PALETTE
    variables = "\n".join(f"  --cg-{name.replace('_', '-')}: {value};" for name, value in p.items())
    return f"""
:root {{
{variables}
  --cg-sans: {SANS};
  --cg-mono: {MONO};
}}
body, .q-page, .q-layout {{
  background: var(--cg-bg) !important;
  color: var(--cg-text);
  font-family: var(--cg-sans);
  -webkit-font-smoothing: antialiased;
}}
.cg-header, .cg-footer {{
  background: var(--cg-surface) !important;
  color: var(--cg-text) !important;
  border-color: var(--cg-border) !important;
}}
.cg-header {{ border-bottom: 1px solid var(--cg-border); }}
.cg-footer {{ border-top: 1px solid var(--cg-border); }}
.cg-card {{
  background: var(--cg-surface) !important;
  color: var(--cg-text) !important;
  border: 1px solid var(--cg-border);
  box-shadow: none !important;
}}
.cg-muted {{ color: var(--cg-muted) !important; }}
.cg-mono, .cg-mono * {{ font-family: var(--cg-mono) !important; }}
.cg-step {{ color: var(--cg-muted); font-size: 0.85rem; }}
.cg-step-done::before {{ content: "✓ "; color: var(--cg-ok); }}
.cg-rewrite {{ color: var(--cg-text); font-style: italic; }}
.cg-error {{ color: var(--cg-bad) !important; }}

/* the answer: markdown, with cited paths as inline code */
.cg-answer {{ color: var(--cg-text); line-height: 1.6; }}
.cg-answer code {{
  font-family: var(--cg-mono);
  font-size: 0.85em;
  background: var(--cg-surface-2);
  color: var(--cg-text);
  border: 1px solid var(--cg-border);
  border-radius: 4px;
  padding: 0.05em 0.35em;
}}
.cg-answer code.cg-cited {{
  color: var(--cg-cite);
  background: var(--cg-cite-bg);
  border-color: #1E4A66;
}}
.cg-answer a {{ color: var(--cg-accent); }}

/* citation chips */
.q-chip.cg-cite {{
  background: var(--cg-cite-bg) !important;
  color: var(--cg-cite) !important;
  border: 1px solid #1E4A66;
  font-family: var(--cg-mono);
  font-size: 0.78rem;
}}
.q-chip.cg-cite.cg-outside {{ color: var(--cg-warn) !important; border-color: #6B4A0B; }}
.q-chip.cg-example {{
  background: var(--cg-surface-2) !important;
  color: var(--cg-text) !important;
  border: 1px solid var(--cg-border);
}}

/* status badges: dark text on bright fills, readable either way */
.q-badge.cg-badge {{ font-weight: 600; letter-spacing: 0.02em; padding: 3px 8px; }}
.q-badge.cg-status-answered {{ background: var(--cg-ok) !important; color: #052E16 !important; }}
.q-badge.cg-status-partial {{ background: var(--cg-warn) !important; color: #2D1B02 !important; }}
.q-badge.cg-status-refused {{
  background: var(--cg-neutral) !important;
  color: #F8FAFC !important;
}}
.q-badge.cg-grounded {{ background: transparent !important; color: var(--cg-ok) !important;
  border: 1px solid var(--cg-ok); }}
.q-badge.cg-ungrounded {{ background: transparent !important; color: var(--cg-bad) !important;
  border: 1px solid var(--cg-bad); }}

/* the source panel */
.cg-drawer {{ background: var(--cg-surface) !important; color: var(--cg-text); }}
.cg-src {{ font-family: var(--cg-mono); font-size: 12.5px; line-height: 1.55; }}
.cg-line {{ white-space: pre; padding-right: 1em; color: var(--cg-text); }}
.cg-ln {{ display: inline-block; width: 4em; color: #5B6B80; user-select: none; }}
.cg-hl {{ background: var(--cg-highlight-bg);
  box-shadow: inset 3px 0 0 var(--cg-highlight-bar); }}
.cg-hl .cg-ln {{ color: var(--cg-highlight-bar); }}

/* inputs, tabs, links */
.cg-input .q-field__control {{ background: var(--cg-surface-2) !important; }}
.cg-input input {{ color: var(--cg-text) !important; }}
.q-tab {{ color: var(--cg-muted); }}
.q-tab--active {{ color: var(--cg-accent); }}
.q-tab-panels, .q-tab-panel {{ background: transparent !important; color: var(--cg-text); }}
a, .cg-link {{ color: var(--cg-accent) !important; }}
.q-message-text {{ background: var(--cg-surface-2) !important; color: var(--cg-text) !important; }}
.q-message-text--sent {{ background: #16324A !important; }}
.q-message-name {{ color: var(--cg-muted); }}
.q-expansion-item {{ color: var(--cg-text); }}
"""


def apply_theme() -> None:
    """Dark mode, the palette's accent for Quasar's components, the fonts and the CSS."""
    ui.dark_mode(True)
    ui.colors(
        primary=PALETTE["accent"],
        positive=PALETTE["ok"],
        warning=PALETTE["warn"],
        negative=PALETTE["bad"],
        dark=PALETTE["surface"],
        dark_page=PALETTE["bg"],
    )
    ui.add_head_html(FONTS)  # a fixed string: no user data
    ui.add_css(_css())
