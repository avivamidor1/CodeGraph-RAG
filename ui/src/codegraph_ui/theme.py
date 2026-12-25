"""Modern high-contrast dark UI: Obsidian/Zinc palette, glassmorphism,
subtle ambient glow, Inter + JetBrains Mono, and smooth micro-interactions.
"""

from nicegui import ui

PALETTE = {
    "bg": "#09090B",  # deep obsidian
    "surface": "#111114",  # elevated cards & panels
    "surface_2": "#18181C",  # inputs, inline code, chips
    "border": "rgba(255, 255, 255, 0.08)",
    "border_strong": "rgba(255, 255, 255, 0.14)",
    "text": "#F4F4F5",
    "muted": "#A1A1AA",
    "accent": "#38BDF8",  # primary cyan accent
    "accent_glow": "rgba(56, 189, 248, 0.16)",
    "cite": "#7DD3FC",
    "cite_bg": "rgba(56, 189, 248, 0.10)",
    "ok": "#4ADE80",
    "warn": "#FBBF24",
    "bad": "#F87171",
    "neutral": "#71717A",
    "highlight_bg": "rgba(250, 204, 21, 0.10)",
    "highlight_bar": "#FACC15",
}

FONTS = (
    '<link rel="preconnect" href="https://fonts.googleapis.com">'
    '<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>'
    '<link rel="stylesheet" href="https://fonts.googleapis.com/css2?'
    'family=Inter:wght@400;500;600;700&family=JetBrains+Mono:wght@400;500&display=swap">'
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
  --cg-radius: 14px;
  --cg-ease: cubic-bezier(0.16, 1, 0.3, 1);
}}

/* Base & subtle ambient top glow */
body, .q-page, .q-layout {{
  background-color: var(--cg-bg) !important;
  background-image: radial-gradient(
    ellipse 80% 50% at 50% -15%,
    rgba(56, 189, 248, 0.10),
    transparent 70%
  ) !important;
  background-attachment: fixed !important;
  color: var(--cg-text);
  font-family: var(--cg-sans);
  font-feature-settings: "cv02", "cv03", "cv04", "cv11";
  letter-spacing: -0.011em;
  -webkit-font-smoothing: antialiased;
}}

/* Minimal scrollbars */
::-webkit-scrollbar {{ width: 6px; height: 6px; }}
::-webkit-scrollbar-track {{ background: transparent; }}
::-webkit-scrollbar-thumb {{
  background: rgba(255, 255, 255, 0.12);
  border-radius: 999px;
}}
::-webkit-scrollbar-thumb:hover {{ background: rgba(255, 255, 255, 0.24); }}

/* Glassmorphic Header & Footer */
.cg-header, .cg-footer {{
  background: rgba(9, 9, 11, 0.72) !important;
  backdrop-filter: blur(16px) saturate(180%);
  -webkit-backdrop-filter: blur(16px) saturate(180%);
  color: var(--cg-text) !important;
  border-color: var(--cg-border) !important;
}}
.cg-header {{ border-bottom: 1px solid var(--cg-border); }}
.cg-footer {{ border-top: 1px solid var(--cg-border); }}

/* Elevated Modern Cards */
.cg-card {{
  background: linear-gradient(180deg, rgba(255, 255, 255, 0.025) 0%, rgba(255, 255, 255, 0.0) 100%),
              var(--cg-surface) !important;
  color: var(--cg-text) !important;
  border: 1px solid var(--cg-border) !important;
  border-radius: var(--cg-radius) !important;
  box-shadow:
    0 12px 32px -12px rgba(0, 0, 0, 0.6),
    inset 0 1px 0 rgba(255, 255, 255, 0.06) !important;
  transition: border-color 0.2s var(--cg-ease), transform 0.2s var(--cg-ease);
}}

.cg-muted {{ color: var(--cg-muted) !important; }}
.cg-mono, .cg-mono * {{ font-family: var(--cg-mono) !important; letter-spacing: 0; }}
.cg-step {{ color: var(--cg-muted); font-size: 0.85rem; }}
.cg-step-done::before {{ content: "✓ "; color: var(--cg-ok); font-weight: 600; }}
.cg-rewrite {{ color: var(--cg-text); font-style: italic; opacity: 0.9; }}
.cg-error {{ color: var(--cg-bad) !important; }}

/* Answer typography & inline code */
.cg-answer {{
  color: var(--cg-text);
  line-height: 1.7;
  font-size: 0.96rem;
}}
.cg-answer code {{
  font-family: var(--cg-mono);
  font-size: 0.84em;
  background: var(--cg-surface-2);
  color: #E4E4E7;
  border: 1px solid var(--cg-border);
  border-radius: 6px;
  padding: 0.12em 0.42em;
}}
.cg-answer code.cg-cited {{
  color: var(--cg-cite);
  background: var(--cg-cite-bg);
  border-color: rgba(56, 189, 248, 0.25);
  transition: background 0.15s var(--cg-ease), border-color 0.15s var(--cg-ease);
}}
.cg-answer code.cg-cited:hover {{
  background: rgba(56, 189, 248, 0.18);
  border-color: rgba(56, 189, 248, 0.45);
}}
.cg-answer a {{
  color: var(--cg-accent);
  text-decoration: none;
  border-bottom: 1px solid rgba(56, 189, 248, 0.35);
  transition: border-color 0.15s ease;
}}
.cg-answer a:hover {{ border-bottom-color: var(--cg-accent); }}

/* Modern Pill Chips */
.q-chip.cg-cite {{
  background: var(--cg-cite-bg) !important;
  color: var(--cg-cite) !important;
  border: 1px solid rgba(56, 189, 248, 0.24);
  border-radius: 999px !important;
  font-family: var(--cg-mono);
  font-size: 0.76rem;
  transition: all 0.18s var(--cg-ease);
}}
.q-chip.cg-cite:hover {{
  background: rgba(56, 189, 248, 0.18) !important;
  border-color: rgba(56, 189, 248, 0.5);
  transform: translateY(-1px);
}}
.q-chip.cg-cite.cg-outside {{
  background: rgba(251, 191, 36, 0.10) !important;
  color: var(--cg-warn) !important;
  border-color: rgba(251, 191, 36, 0.28);
}}
.q-chip.cg-example {{
  background: rgba(255, 255, 255, 0.04) !important;
  color: var(--cg-text) !important;
  border: 1px solid var(--cg-border);
  border-radius: 999px !important;
  transition: all 0.18s var(--cg-ease);
}}
.q-chip.cg-example:hover {{
  background: rgba(255, 255, 255, 0.09) !important;
  border-color: var(--cg-border-strong);
  transform: translateY(-1px);
}}

/* Translucent Status Badges (Linear / Vercel style) */
.q-badge.cg-badge {{
  font-weight: 500;
  font-size: 0.74rem;
  letter-spacing: 0.02em;
  padding: 4px 10px;
  border-radius: 999px !important;
}}
.q-badge.cg-status-answered {{
  background: rgba(74, 222, 128, 0.12) !important;
  color: var(--cg-ok) !important;
  border: 1px solid rgba(74, 222, 128, 0.28);
}}
.q-badge.cg-status-partial {{
  background: rgba(251, 191, 36, 0.12) !important;
  color: var(--cg-warn) !important;
  border: 1px solid rgba(251, 191, 36, 0.28);
}}
.q-badge.cg-status-refused {{
  background: rgba(113, 113, 122, 0.16) !important;
  color: #D4D4D8 !important;
  border: 1px solid rgba(113, 113, 122, 0.32);
}}
.q-badge.cg-grounded {{
  background: rgba(74, 222, 128, 0.08) !important;
  color: var(--cg-ok) !important;
  border: 1px solid rgba(74, 222, 128, 0.3);
}}
.q-badge.cg-ungrounded {{
  background: rgba(248, 113, 113, 0.08) !important;
  color: var(--cg-bad) !important;
  border: 1px solid rgba(248, 113, 113, 0.3);
}}

/* Source Drawer */
.cg-drawer {{
  background: rgba(17, 17, 20, 0.88) !important;
  backdrop-filter: blur(20px);
  -webkit-backdrop-filter: blur(20px);
  border-left: 1px solid var(--cg-border);
  color: var(--cg-text);
}}
.cg-src {{ font-family: var(--cg-mono); font-size: 12.5px; line-height: 1.65; }}
.cg-line {{ white-space: pre; padding-right: 1em; color: var(--cg-text); }}
.cg-ln {{ display: inline-block; width: 4em; color: #52525B; user-select: none; }}
.cg-hl {{
  background: var(--cg-highlight-bg);
  box-shadow: inset 2px 0 0 var(--cg-highlight-bar);
}}
.cg-hl .cg-ln {{ color: var(--cg-highlight-bar); }}

/* Inputs with focus glow */
.cg-input .q-field__control {{
  background: var(--cg-surface-2) !important;
  border: 1px solid var(--cg-border);
  border-radius: 12px !important;
  transition: border-color 0.2s var(--cg-ease), box-shadow 0.2s var(--cg-ease);
}}
.cg-input .q-field__control:before,
.cg-input .q-field__control:after {{
  display: none !important;
}}
.cg-input.q-field--focused .q-field__control {{
  border-color: rgba(56, 189, 248, 0.55) !important;
  box-shadow: 0 0 0 3px var(--cg-accent-glow) !important;
}}
.cg-input input {{ color: var(--cg-text) !important; }}

/* Tabs, Buttons & Chat bubbles */
.q-tab {{
  color: var(--cg-muted);
  text-transform: none !important;
  font-weight: 500;
  border-radius: 8px;
  transition: color 0.15s ease, background 0.15s ease;
}}
.q-tab:hover {{ color: var(--cg-text); background: rgba(255, 255, 255, 0.04); }}
.q-tab--active {{ color: var(--cg-text) !important; }}
.q-tab-panels, .q-tab-panel {{ background: transparent !important; color: var(--cg-text); }}

.q-btn {{
  text-transform: none !important;
  font-weight: 500;
  border-radius: 10px !important;
  transition: transform 0.15s var(--cg-ease), box-shadow 0.2s var(--cg-ease);
}}
.q-btn:active {{ transform: scale(0.98); }}

a, .cg-link {{ color: var(--cg-accent) !important; }}

.q-message-text {{
  background: var(--cg-surface-2) !important;
  color: var(--cg-text) !important;
  border: 1px solid var(--cg-border);
  border-radius: 16px !important;
  padding: 12px 16px !important;
}}
/* Quasar colors the text of a sent message black, on the element inside the bubble. */
.q-message-text-content {{ color: var(--cg-text) !important; }}
.q-message-text:before {{ display: none !important; }}
.q-message-text--sent {{
  background: linear-gradient(
    135deg, rgba(56, 189, 248, 0.20), rgba(99, 102, 241, 0.18)
  ) !important;
  border-color: rgba(56, 189, 248, 0.28) !important;
}}
.q-message-name {{ color: var(--cg-muted); font-size: 0.78rem; margin-bottom: 4px; }}
.q-expansion-item {{
  color: var(--cg-text);
  border-radius: 10px;
}}

/* Phones: a tighter header, long examples wrap */
.q-chip.cg-example {{ max-width: 100%; height: auto; min-height: 2em; }}
.q-chip.cg-example .q-chip__content {{ white-space: normal; }}
@media (max-width: 599px) {{
  .cg-header .q-btn {{ padding: 4px 8px; }}
}}

/* People: landing, sign-in, admin (12.7) */
.cg-hero {{
  font-size: clamp(1.9rem, 5vw, 2.9rem);
  font-weight: 650;
  line-height: 1.12;
  letter-spacing: -0.035em;
  text-wrap: balance;
}}
.cg-lead {{ color: var(--cg-muted); font-size: 1.05rem; line-height: 1.6; max-width: 38rem; }}
.cg-number {{
  font-size: 1.9rem;
  font-weight: 650;
  line-height: 1.1;
  letter-spacing: -0.03em;
  font-variant-numeric: tabular-nums;
}}
/* captions: Quasar's dark default is too faint on these cards */
.cg-recorded .q-item__label--caption {{ color: var(--cg-muted); }}
.cg-recorded + .cg-recorded {{ border-top: 1px solid var(--cg-border); }}
.cg-ok {{ color: var(--cg-ok) !important; }}
.cg-budget {{ font-variant-numeric: tabular-nums; }}
.cg-trap {{
  position: absolute !important;
  left: -9999px;
  width: 1px;
  height: 1px;
  overflow: hidden;
}}
.q-dialog .cg-card {{ min-width: min(30rem, 88vw); }}
.cg-user + .cg-user {{ border-top: 1px solid var(--cg-border); }}
.cg-user {{ padding: 14px 0; }}
.cg-input .q-field__label, .cg-input .q-field__native {{ color: var(--cg-text); }}
"""


def apply_theme(*, web_fonts: bool = True) -> None:
    """Modern dark theme: Obsidian palette, glassmorphism, Inter/JetBrains Mono, smooth polish.
    Without ``web_fonts`` the page loads nothing from another site."""
    ui.dark_mode(True)
    ui.colors(
        primary=PALETTE["accent"],
        positive=PALETTE["ok"],
        warning=PALETTE["warn"],
        negative=PALETTE["bad"],
        dark=PALETTE["surface"],
        dark_page=PALETTE["bg"],
    )
    if web_fonts:
        ui.add_head_html(FONTS)
    ui.add_css(_css())
