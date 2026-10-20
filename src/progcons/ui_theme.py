"""Per-page appearance: light by default, independent of OS and other sessions."""
from __future__ import annotations

PALETTES = {
    "light": {"background": "#ffffff", "surface": "#f8fafc", "text": "#0f172a",
              "muted": "#475569", "border": "#cbd5e1", "accent": "#1d4ed8",
              "progressive": "#1d4ed8", "conservative": "#b91c1c", "neutral": "#475569",
              "balanced": "#6d28d9", "grid": "#e2e8f0"},
    "dark": {"background": "#0e1117", "surface": "#161b25", "text": "#f1f5f9",
             "muted": "#cbd5e1", "border": "#475569", "accent": "#93c5fd",
             "progressive": "#93c5fd", "conservative": "#fca5a5", "neutral": "#cbd5e1",
             "balanced": "#c4b5fd", "grid": "#334155"},
}


def resolve_theme(value: str | None) -> str:
    return value if value in PALETTES else "light"


def theme_css(theme: str) -> str:
    theme = resolve_theme(theme)
    palette = PALETTES[theme]
    variables = ";".join(f"--pc-{key}:{value}" for key, value in palette.items())
    return f"""<style>
    :root {{ {variables}; color-scheme:{theme}; }}
    body, [data-testid="stApp"], [data-testid="stAppViewContainer"],
    [data-testid="stMain"] {{background:var(--pc-background)!important; color:var(--pc-text)!important;}}
    [data-testid="stMarkdownContainer"], [data-testid="stHeading"],
    [data-testid="stWidgetLabel"], [data-testid="stMetricValue"] {{color:var(--pc-text)!important;}}
    [data-testid="stCaptionContainer"], .claim-basis, .issue-kicker,
    .briefing-banner span, .keyword-cloud-empty {{color:var(--pc-muted)!important;}}
    [data-testid="stCaptionContainer"], [data-testid="stCaptionContainer"] p
      {{color:var(--pc-muted)!important; opacity:1!important;}}
    .app-nav {{background:var(--pc-surface)!important; color:var(--pc-text)!important;
               border-color:var(--pc-border)!important;}}
    .app-menu {{flex:1; min-width:0;}}
    .app-menu a.active, .perspective-link,
    [data-testid="stMarkdownContainer"] a:not(.time-slot):not(.app-brand):not(.theme-toggle):not(.briefing-toc a):not(.app-menu a)
      {{color:var(--pc-accent)!important;}}
    .app-menu a.active {{color:var(--pc-accent)!important;}}
    .theme-toggle {{display:inline-flex; align-items:center; justify-content:center; flex-shrink:0;
                   width:36px; height:36px; border:1px solid var(--pc-border); border-radius:50%;
                   color:var(--pc-text)!important; background:var(--pc-surface); font-size:1.3rem;}}
    .theme-toggle:hover {{background:var(--pc-grid);}}
    .theme-toggle:focus-visible {{outline:2px solid var(--pc-accent); outline-offset:3px;}}
    .briefing-banner, .keyword-cloud-card {{background:var(--pc-surface)!important;
                                          border-color:var(--pc-border)!important;}}
    .topic-tag, .comment-badge, .time-slot {{border-color:var(--pc-border)!important;
                                         color:var(--pc-muted)!important;}}
    .time-slot.active {{background:#1d4ed8!important; border-color:#1d4ed8!important; color:white!important;}}
    .perspective-progressive, .badge-progressive, .keyword-cloud-progressive .keyword-cloud-word,
    .keyword-cloud-progressive .keyword-cloud-heading {{color:var(--pc-progressive)!important;}}
    .perspective-conservative, .badge-conservative, .keyword-cloud-conservative .keyword-cloud-word,
    .keyword-cloud-conservative .keyword-cloud-heading {{color:var(--pc-conservative)!important;}}
    .badge-balanced {{color:var(--pc-balanced)!important;}}
    .keyword-cloud-neutral .keyword-cloud-word, .keyword-cloud-neutral .keyword-cloud-heading
      {{color:var(--pc-neutral)!important;}}
    [data-testid="stExpander"], [data-testid="stVerticalBlockBorderWrapper"] {{border-color:var(--pc-border)!important;}}
    [data-testid="stExpander"] summary, [data-testid="stRadio"] label,
    [data-testid="stSelectbox"] label {{color:var(--pc-text)!important;}}
    [data-testid="stExpander"] details {{background:var(--pc-surface)!important; border-color:var(--pc-border)!important;}}
    [data-baseweb="select"] > div, [data-baseweb="input"], [data-baseweb="input"] input,
    [data-baseweb="popover"] [role="listbox"], [role="option"]
      {{background:var(--pc-surface)!important; color:var(--pc-text)!important;}}
    [data-baseweb="select"] span {{color:var(--pc-text)!important;}}
    [data-testid="stSelectbox"] [role="group"],
    [data-testid="stSelectbox"] [role="combobox"],
    [data-testid="stSelectbox"] button, [role="listbox"]
      {{background:var(--pc-surface)!important; color:var(--pc-text)!important;
        border-color:var(--pc-border)!important;}}
    [role="option"][aria-selected="true"] {{background:var(--pc-grid)!important;}}
    [data-testid="stDateInput"] [data-baseweb="input"],
    [data-testid="stDateInputField"], [data-testid="stDateInput"] [role="group"],
    [data-testid="stDateInput"] [data-type], [data-testid="stDateInput"] input
      {{background:var(--pc-surface)!important; color:var(--pc-text)!important;}}
    [data-testid="stDateInputField"] {{border-color:var(--pc-border)!important;}}
    [data-baseweb="calendar"], [data-baseweb="calendar"] button,
    [data-baseweb="calendar"] div {{background:var(--pc-surface); color:var(--pc-text);}}
    [data-testid="stDateInputCalendar"] {{background:var(--pc-surface)!important;
        color:var(--pc-text)!important; border-color:var(--pc-border)!important;}}
    [data-testid="stDateInputCalendar"] button,
    [data-testid="stDateInputCalendar"] [role="button"],
    [data-testid="stDateInputCalendar"] th
      {{background:var(--pc-surface)!important; color:var(--pc-text)!important;}}
    [data-testid="stDateInputCalendar"] [data-selected="true"]
      {{background:#1d4ed8!important; color:white!important;}}
    [data-testid="stDateInputCalendar"] [data-disabled="true"] {{opacity:.35;}}
    [data-testid="stDateInputCalendar"] [role="button"]:hover:not([data-disabled="true"])
      {{outline:1px solid var(--pc-accent);}}
    [data-testid="stAlert"] {{background:var(--pc-surface)!important; color:var(--pc-text)!important;}}
    button[data-testid^="stBaseButton"] {{background:var(--pc-surface); color:var(--pc-text); border-color:var(--pc-border);}}
    hr {{border-color:var(--pc-border)!important;}}
    @media (max-width:700px) {{
      .app-nav-inner {{position:relative;}}
      .app-brand {{padding-right:45px;}}
      .theme-toggle {{position:absolute; right:1rem; top:.4rem;}}
    }}
    </style>"""


def apply_plot_theme(figure, theme: str):
    theme = resolve_theme(theme)
    palette = PALETTES[theme]
    figure.update_layout(template="plotly_dark" if theme == "dark" else "plotly_white",
                         paper_bgcolor=palette["background"], plot_bgcolor=palette["background"],
                         font={"color": palette["text"]},
                         hoverlabel={"bgcolor": palette["surface"], "font_color": palette["text"]})
    figure.update_xaxes(color=palette["muted"], gridcolor=palette["grid"])
    figure.update_yaxes(color=palette["muted"], gridcolor=palette["grid"])
    figure.update_traces(textfont_color=palette["text"], selector={"type": "scatter"})
    return figure
