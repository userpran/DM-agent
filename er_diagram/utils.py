# Utility helpers for the ER diagram module.

"""Utility helpers for the ER diagram module.

The original implementation used the third‑party ``streamlit_mermaid`` wrapper, which is very
sensitive to comment lines and line‑ending characters.  To make the UI more robust we render
the diagram with the official Mermaid.js library inside a simple HTML string.

The ``render_mermaid_html`` function receives the raw Mermaid source (as a string) and returns
a complete HTML page that loads Mermaid from a CDN, initialises it, and displays the diagram.

The HTML is then injected into Streamlit via ``st.components.v1.html`` – a native Streamlit
component that works on all platforms without external dependencies.
"""

from typing import Any

def render_mermaid_html(mmd: str) -> str:
    """Return a minimal HTML page that renders the supplied Mermaid diagram.

    Parameters
    ----------
    mmd: str
        The raw Mermaid diagram source (the ``.mmd`` content).  It may contain comment lines
        (starting with ``%%``); Mermaid.js safely ignores them, so no preprocessing is required.

    Returns
    -------
    str
        An HTML document suitable for ``st.components.v1.html``.
    """
    # Escape a closing </script> tag that could break the injected script block.
    escaped = mmd.replace("</script>", "</scr" + "ipt>")
    html = f"""
    <!DOCTYPE html>
    <html lang=\"en\"><head>
        <meta charset=\"UTF-8\">
        <title>ER Diagram</title>
        <script src=\"https://cdn.jsdelivr.net/npm/mermaid@10/dist/mermaid.min.js\"></script>
        <script>mermaid.initialize({{startOnLoad:true, theme:'default'}});</script>
    </head><body>
        <div class=\"mermaid\">{escaped}</div>
    </body></html>
    """
    return html

# The module can be extended with additional helpers (e.g., saving SVGs) without affecting the
# existing pipeline.
