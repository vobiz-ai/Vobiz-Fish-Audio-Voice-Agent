"""Build the client-facing preview page: fish-audio-vobiz-integration-docs-preview.html.

Reuses the Vobiz docs styling and shows docs/architecture.svg inline.
    python docs/build_page.py
"""
from pathlib import Path

here = Path(__file__).parent
svg = (here / "architecture.svg").read_text(encoding="utf-8")
body = (here / "page.body.html").read_text(encoding="utf-8").replace("<!--SVG-->", svg)

import base64, mimetypes, re


def embed(m):
    f = here / "images" / m.group(1)
    mime = mimetypes.guess_type(f.name)[0] or "application/octet-stream"
    return f'src="data:{mime};base64,{base64.b64encode(f.read_bytes()).decode()}"'


body = re.sub(r'src="images/([^"]+)"', embed, body)  # one self-contained file

css = """
:root { --primary:#E83C00; --primary-dark:#c93400; --bg:#fff; --bg-soft:#f8f8f9; --ink:#0b0c0e; --text:#3f4147;
  --muted:#6b6f78; --line:#ececef; --line-strong:#dedfe3; --code-bg:#f6f6f7; --code-ink:#24262b;
  --note-bg:#eff6ff; --note-line:#bfdbfe; --note-ink:#1e40af; --warn-bg:#fff7ed; --warn-line:#fed7aa; --warn-ink:#9a3412;
  --sans:"Inter",ui-sans-serif,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;
  --mono:"JetBrains Mono",ui-monospace,SFMono-Regular,Menlo,monospace; color-scheme: light; }
@media (prefers-color-scheme: dark) { :root:not([data-theme="light"]) { --primary:#E86A00; --primary-dark:#ffa94d;
  --bg:#110d0b; --bg-soft:#1a1512; --ink:#f4efec; --text:#cfc6c1; --muted:#9b908a; --line:#241e1a; --line-strong:#332b26;
  --code-bg:#18130f; --code-ink:#ece5e0; --note-bg:#0f1a2e; --note-line:#1e3a8a; --note-ink:#93c5fd;
  --warn-bg:#2a1608; --warn-line:#7c2d12; --warn-ink:#fdba74; color-scheme: dark; } }
:root[data-theme="dark"] { --primary:#E86A00; --primary-dark:#ffa94d; --bg:#110d0b; --bg-soft:#1a1512; --ink:#f4efec;
  --text:#cfc6c1; --muted:#9b908a; --line:#241e1a; --line-strong:#332b26; --code-bg:#18130f; --code-ink:#ece5e0;
  --note-bg:#0f1a2e; --note-line:#1e3a8a; --note-ink:#93c5fd; --warn-bg:#2a1608; --warn-line:#7c2d12; --warn-ink:#fdba74; color-scheme: dark; }
* { box-sizing: border-box; }
html { scroll-behavior: smooth; scroll-padding-top: 120px; }
body { margin:0; background: var(--bg); color: var(--text); font-family: var(--sans); font-size: 15.5px; line-height: 1.7; }
a { color: var(--primary); text-decoration: none; } a:hover { text-decoration: underline; text-underline-offset: 3px; }
a:focus-visible, button:focus-visible, summary:focus-visible { outline: 2px solid var(--primary); outline-offset: 2px; border-radius: 6px; }
code { font-family: var(--mono); font-size: .86em; background: var(--code-bg); border: 1px solid var(--line); border-radius: 6px; padding: 1px 6px; color: var(--code-ink); overflow-wrap: anywhere; }
.topbar { position: sticky; top: 0; z-index: 20; background: color-mix(in srgb, var(--bg) 92%, transparent); backdrop-filter: blur(10px); border-bottom: 1px solid var(--line); }
.topbar-inner { max-width: 1440px; margin: 0 auto; padding: 0 max(16px, 2vw); }
.toprow { display:flex; align-items:center; gap:16px; height:60px; }
.logo { display:flex; align-items:center; gap:8px; font-weight:700; font-size:18px; color:var(--ink); letter-spacing:-.02em; }
.logo-mark { width:26px; height:26px; border-radius:7px; background:var(--primary); display:grid; place-items:center; color:#fff; font-size:14px; }
.logo small { font-weight:500; color:var(--muted); font-size:13px; margin-left:4px; }
.top-actions { margin-left:auto; display:flex; gap:10px; align-items:center; font-size:13.5px; }
.theme, .copy-page { background:none; border:1px solid var(--line-strong); border-radius:999px; color:var(--text); font:inherit; font-size:12.5px; padding:4px 12px; cursor:pointer; white-space:nowrap; }
.btn-dash { background:var(--ink); color:var(--bg); border-radius:999px; padding:6px 14px; font-weight:500; } .btn-dash:hover { text-decoration:none; }
.tabs { display:flex; gap:22px; height:44px; align-items:stretch; font-size:13.5px; overflow-x:auto; }
.tab { display:flex; align-items:center; color:var(--muted); border-bottom:2px solid transparent; white-space:nowrap; }
.tab.on { color:var(--ink); font-weight:600; border-bottom-color:var(--primary); }
.layout { max-width:1440px; margin:0 auto; display:grid; grid-template-columns:260px minmax(0,1fr) 230px; padding:0 max(16px,2vw); }
.sidebar { position:sticky; top:104px; height:calc(100vh - 104px); overflow-y:auto; padding:28px 18px 40px 0; font-size:13.5px; }
.side-group { font-weight:600; color:var(--ink); font-size:12.5px; margin:0 0 8px 10px; }
.side-list { list-style:none; margin:0 0 22px; padding:0; }
.side-list li a { display:block; padding:4px 10px; border-radius:8px; color:var(--text); }
.side-list li a.on { color:var(--primary); background:color-mix(in srgb, var(--primary) 10%, transparent); font-weight:500; }
.badge { font-size:10.5px; font-weight:600; background:var(--primary); color:#fff; border-radius:999px; padding:1px 7px; margin-left:4px; }
main { min-width:0; padding:36px 48px 80px; } article { max-width:800px; margin:0 auto; }
.toc { position:sticky; top:104px; height:calc(100vh - 104px); overflow-y:auto; padding:36px 0 40px 8px; font-size:13px; }
.toc-title { font-weight:600; color:var(--ink); margin-bottom:10px; }
.toc ul { list-style:none; margin:0; padding:0; border-left:1px solid var(--line); }
.toc li a { display:block; padding:3px 0 3px 14px; color:var(--muted); }
h1 { color:var(--ink); font-size:clamp(26px,3vw,36px); line-height:1.2; letter-spacing:-.025em; margin:0 0 14px; font-weight:600; }
h2 { color:var(--ink); font-size:22px; letter-spacing:-.01em; margin:44px 0 12px; font-weight:600; }
h3 { color:var(--ink); font-size:17px; margin:26px 0 8px; font-weight:600; }
.lead { font-size:17px; color:var(--text); } p { margin:0 0 14px; } ol, ul { margin:0 0 16px; padding-left:22px; } li { margin:4px 0; }
strong { color:var(--ink); font-weight:600; }
.callout { display:flex; border:1px solid; border-radius:12px; padding:12px 16px; margin:18px 0; font-size:14.5px; background:var(--note-bg); border-color:var(--note-line); color:var(--note-ink); }
.callout.warn { background:var(--warn-bg); border-color:var(--warn-line); color:var(--warn-ink); }
.callout strong, .callout code { color:inherit; }
.codeblock { border:1px solid var(--line-strong); border-radius:12px; overflow:hidden; margin:16px 0; background:var(--code-bg); }
.code-head { display:flex; align-items:center; justify-content:space-between; padding:7px 14px; border-bottom:1px solid var(--line); font-size:12.5px; color:var(--muted); }
.code-head .copy { background:none; border:1px solid var(--line-strong); border-radius:6px; color:var(--muted); font:inherit; font-size:11.5px; padding:1px 8px; cursor:pointer; }
pre { margin:0; padding:14px 16px; overflow-x:auto; font-family:var(--mono); font-size:13px; line-height:1.7; color:var(--code-ink); }
pre code { background:none; border:0; padding:0; font-size:inherit; overflow-wrap:normal; }
.table-wrap { overflow-x:auto; margin:14px 0 18px; border:1px solid var(--line-strong); border-radius:12px; }
table { border-collapse:collapse; width:100%; font-size:13.5px; line-height:1.55; }
th, td { text-align:left; padding:9px 14px; border-bottom:1px solid var(--line); vertical-align:top; }
th { color:var(--ink); font-weight:600; background:var(--bg-soft); } tr:last-child td { border-bottom:0; }
.vlogo { display:block; width:auto; }
.logo .vlogo { height:24px; }
.dark-only { display:none; }
:root[data-theme="dark"] .light-only { display:none; } :root[data-theme="dark"] .dark-only { display:block; }
@media (prefers-color-scheme: dark) { :root:not([data-theme="light"]) .light-only { display:none; } :root:not([data-theme="light"]) .dark-only { display:block; } }
.lockup { display:flex; align-items:center; gap:16px; margin:6px 0 4px; flex-wrap:wrap; }
.lockup .times { color:var(--muted); font-size:22px; }
.partner { display:flex; align-items:center; gap:10px; font-size:20px; color:var(--ink); }
.partner img { border-radius:50%; }
figure { margin:18px 0; } figure img { width:100%; height:auto; border:1px solid var(--line-strong); border-radius:12px; display:block; }
figure.narrow img { max-width:420px; }
figcaption { color:var(--muted); font-size:13.5px; margin-top:8px; }
.diagram { margin:18px 0; border:1px solid var(--line-strong); border-radius:12px; padding:14px; background:var(--bg-soft); overflow-x:auto; }
.diagram svg { width:100%; min-width:640px; height:auto; display:block; }
.video { aspect-ratio:16/9; border:1px solid var(--line-strong); border-radius:12px; background:linear-gradient(135deg, var(--ink), color-mix(in srgb, var(--primary) 55%, var(--ink))); display:grid; place-items:center; text-align:center; color:#fff; }
.vmark { font-size:clamp(20px,4vw,34px); font-weight:700; letter-spacing:-.02em; } .vsoon { margin-top:8px; opacity:.8; font-size:14px; }
.caption { color:var(--muted); font-size:13.5px; margin-top:8px; }
details { border:1px solid var(--line-strong); border-radius:12px; padding:0 16px; margin:10px 0; }
summary { cursor:pointer; padding:12px 0; font-weight:600; color:var(--ink); } details p { margin:0 0 14px; }
.cards { display:grid; grid-template-columns:repeat(auto-fit,minmax(200px,1fr)); gap:12px; margin:14px 0; }
.card { display:flex; flex-direction:column; gap:4px; border:1px solid var(--line-strong); border-radius:12px; padding:14px 16px; color:var(--text); }
.card:hover { border-color:var(--primary); text-decoration:none; } .card strong { color:var(--ink); } .card span { font-size:13.5px; color:var(--muted); }
.foot { margin-top:56px; padding-top:18px; border-top:1px solid var(--line); color:var(--muted); font-size:13.5px; }
.pager { display:flex; justify-content:space-between; margin-top:18px; }
@media (max-width:1180px) { .layout { grid-template-columns:240px minmax(0,1fr); } .toc { display:none; } }
@media (max-width:820px) { .layout { grid-template-columns:minmax(0,1fr); padding:0 16px; } .sidebar { display:none; } main { padding:24px 0 64px; } .btn-dash { display:none; } }
"""

html = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Fish Audio + Vobiz | AI Voice Agent - Vobiz</title>
<meta name="description" content="Put a Fish Audio voice on a Vobiz phone number: Gemini Live hears the caller, Fish Audio speaks, one WebSocket carries the call.">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&family=JetBrains+Mono:wght@400;500&display=swap">
<style>{css}</style>
</head>
<body>
{body}
</body>
</html>
"""
out = here.parent / "fish-audio-vobiz-integration-docs-preview.html"
out.write_text(html, encoding="utf-8")
print("wrote", out, len(html), "bytes")
